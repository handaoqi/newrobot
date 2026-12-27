import threading
import time
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from bike_bot.playback_scheduler import PlaybackScheduler


def wait_for(predicate):
    deadline = time.monotonic() + 2
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("scheduler did not make progress")
        time.sleep(0.005)


def command(identifier, **payload):
    return {"id": identifier, "action": "play_audio", "payload": payload}


def test_alert_preempts_narration_then_resumes_same_session_after_all_alerts():
    events = []
    owner = SimpleNamespace(_playback_lock=threading.Lock(), _active_processes=[], report=Mock(), interrupt_current=Mock())
    sessions = []
    first = threading.Event()
    def handle(cmd, cancel, *, session):
        events.append(cmd["id"])
        sessions.append(session)
        if len(events) == 1:
            first.set()
            assert cancel.wait(2)
        elif cmd["id"] == 2:
            time.sleep(0.03)
    owner.handle_command = handle
    scheduler = PlaybackScheduler(owner)
    try:
        intro = command(1, resume_policy="sentence", segments=[{"audio_url": "test"}])
        scheduler.submit(intro)
        assert first.wait(2)
        scheduler.submit(command(2, alert_skill="low_battery"))
        scheduler.submit(command(3, alert_skill="obstacle"))
        scheduler.submit(command(3, alert_skill="obstacle"))
        wait_for(lambda: len(events) == 4)
        assert events == [1, 2, 3, 1]
        assert sessions[0] is sessions[-1]
    finally:
        scheduler.close()


def test_blocking_speech_keeps_fifo_order():
    events = []
    release = threading.Event()
    owner = SimpleNamespace(_playback_lock=threading.Lock(), _active_processes=[], report=Mock(), interrupt_current=Mock())
    def handle(cmd, cancel, *, session):
        events.append(cmd["id"])
        if cmd["id"] == 1:
            release.wait(2)
            assert not cancel.is_set()
    owner.handle_command = handle
    scheduler = PlaybackScheduler(owner)
    try:
        scheduler.submit(command(1, blocking_fifo=True))
        wait_for(lambda: events)
        scheduler.submit(command(2, blocking_fifo=True))
        scheduler.submit(command(3, blocking_fifo=True))
        release.set()
        wait_for(lambda: len(events) == 3)
        assert events == [1, 2, 3]
    finally:
        release.set()
        scheduler.close()
