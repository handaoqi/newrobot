import sys
import threading
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from bike_bot import narration, sync_audio_player
from bike_bot.playback_scheduler import PlaybackSession


def wav(path, frames, value=b"\x01\x00\x02\x00"):
    with wave.open(str(path), "wb") as target:
        target.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
        target.writeframes(value * frames)
    return path


def test_resume_rewinds_to_sentence_boundary_and_preserves_whole_remaining_sentence(tmp_path, monkeypatch):
    full = wav(tmp_path / "full.wav", 144000)
    job = PlaybackSession({"id": 1, "payload": {"output_targets": ["3588_bluetooth"]}})
    job.pcm, job.boundaries, job.played_frame = full, [0, 48000], 72000
    owner = SimpleNamespace(cache_dir=tmp_path, report=Mock())
    def play(_owner, remaining, _cancel, **kwargs):
        with wave.open(str(remaining), "rb") as source:
            assert source.getnframes() == 96000
        kwargs["progress"](0.5)
        return "finished"
    monkeypatch.setattr(narration, "play_scheduled_outputs", play)
    assert narration.play(owner, job) == "finished"
    assert job.played_frame == 72000
    assert full.exists()
    assert owner.report.call_args.args[2]["sentence_index"] == 1
    assert list(tmp_path.glob("narration-*")) == []


def test_preparing_segments_joins_pcm_without_losing_first_or_last_frame(tmp_path):
    sources = [wav(tmp_path / "one.wav", 100), wav(tmp_path / "two.wav", 200, b"\x03\x00\x04\x00")]
    owner = SimpleNamespace(cache_dir=tmp_path, _download_audio=Mock(side_effect=sources))
    def convert(source, _cancel, **kwargs):
        assert kwargs == {"alert_mode": False}
        path = tmp_path / (source.stem + "-pcm.wav")
        path.write_bytes(source.read_bytes())
        return path
    owner._prepare_sync_pcm = convert
    job = PlaybackSession({"payload": {"segments": [{"audio_url": "one"}, {"audio_url": "two"}]}})
    narration.prepare(owner, job)
    try:
        assert job.boundaries == [0, 100]
        with wave.open(str(job.pcm), "rb") as result:
            data = result.readframes(300)
            assert result.getnframes() == 300
            assert data[:4] == b"\x01\x00\x02\x00"
            assert data[-4:] == b"\x03\x00\x04\x00"
    finally:
        job.cleanup()


def test_pulse_warms_same_stream_and_drains_tail_with_larger_buffer(tmp_path, monkeypatch):
    path = wav(tmp_path / "speech.wav", 4800)
    library = Mock()
    library.pa_simple_new.return_value = 1
    library.pa_simple_write.return_value = 0
    library.pa_simple_drain.return_value = 0
    library.pa_simple_get_latency.return_value = 400000
    monkeypatch.setattr(sync_audio_player.ctypes, "CDLL", lambda _: library)
    player = sync_audio_player.PulsePlayer("bluez_sink.test", path)
    assert library.pa_simple_new.call_args.args[7]._obj.tlength == 192000
    assert library.pa_simple_write.call_args.args[2] == 576000
    player.play_at(0)
    assert library.pa_simple_write.call_args.args[2] == 57600
    library.pa_simple_drain.assert_called_once()
    player.close()
    library.pa_simple_free.assert_called_once_with(1)


def test_priming_is_nonzero_low_level_stereo_and_keeps_speech_separate():
    import array
    data = sync_audio_player.priming_frames(960)
    values = array.array("h", data)
    assert len(data) == 960 * 4
    assert max(abs(value) for value in values) <= 128
    assert any(values)
    assert values[::2] == values[1::2]
