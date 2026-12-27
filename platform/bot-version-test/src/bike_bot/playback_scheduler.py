from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass, field


LOGGER = logging.getLogger(__name__)
ALERT_SOURCES = {"vision_bicycle_auto", "patrol_obstacle_speech", "low_battery"}


def is_alert(command):
    payload = command.get("payload") or {}
    return bool(payload.get("alert_skill")) or payload.get("source") in ALERT_SOURCES


@dataclass
class PlaybackSession:
    command: dict
    cancel: threading.Event = field(default_factory=threading.Event)
    reason: str = ""
    pcm: object = None
    boundaries: list = field(default_factory=list)
    played_frame: int = 0

    @property
    def resumable(self):
        payload = self.command.get("payload") or {}
        return (payload.get("resume_policy") == "sentence" and bool(payload.get("segments"))) or bool(payload.get("blocking_fifo"))

    def cleanup(self):
        if self.pcm is not None:
            self.pcm.unlink(missing_ok=True)
            self.pcm = None


class PlaybackScheduler:
    """One player owner, FIFO alerts, and one replaceable/resumable narration."""

    def __init__(self, owner):
        self.owner = owner
        self.condition = threading.Condition()
        self.alerts = deque()
        self.fifo = deque()
        self.narration = None
        self.active = None
        self.closed = False
        self.seen = deque(maxlen=1024)
        self.thread = threading.Thread(target=self._run, name="audio-scheduler", daemon=True)
        self.thread.start()

    def submit(self, command):
        discarded = None
        interrupted = None
        with self.condition:
            if self.closed or command["id"] in self.seen:
                return
            self.seen.append(command["id"])
            job = PlaybackSession(command)
            if is_alert(command):
                self.alerts.append(job)
                if self.active and not is_alert(self.active.command):
                    self.active.reason = "pause" if self.active.resumable else "replace"
                    self.active.cancel.set()
                    interrupted = self.active
            elif (command.get("payload") or {}).get("blocking_fifo"):
                self.fifo.append(job)
            else:
                discarded, self.narration = self.narration, job
                if self.active and not is_alert(self.active.command):
                    self.active.reason = "replace"
                    self.active.cancel.set()
                    interrupted = self.active
            self.condition.notify()
        if discarded:
            self._discard(discarded)
        if interrupted:
            with self.owner._playback_lock:
                processes = list(self.owner._active_processes) if self.owner._active_cancel is interrupted.cancel else []
            for process in processes:
                if process.poll() is None:
                    process.terminate()

    def _discard(self, job):
        job.cleanup()
        try:
            self.owner.report(job.command["id"], "superseded", {"reason": "newer_narration"}, "replaced by a newer announcement")
        except Exception:
            LOGGER.exception("unable to report replaced narration")

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.alerts or self.fifo or self.narration)
                if self.closed:
                    return
                if self.alerts:
                    job = self.alerts.popleft()
                elif self.fifo:
                    job = self.fifo.popleft()
                else:
                    job, self.narration = self.narration, None
                self.active = job
                with self.owner._playback_lock:
                    self.owner._active_cancel = job.cancel
                    self.owner._active_processes = []
            try:
                self.owner.handle_command(job.command, job.cancel, session=job)
            except Exception:
                LOGGER.exception("audio session failed id=%s", job.command["id"])
            finally:
                discard = False
                with self.condition:
                    if job.reason == "pause" and job.resumable and not self.closed and (
                        (job.command.get("payload") or {}).get("blocking_fifo") or self.narration is None
                    ):
                        job.cancel.clear()
                        job.reason = ""
                        if (job.command.get("payload") or {}).get("blocking_fifo"):
                            self.fifo.appendleft(job)
                        else:
                            self.narration = job
                    else:
                        discard = job.reason == "pause"
                        job.cleanup()
                    self.active = None
                if discard:
                    self._discard(job)

    def close(self):
        with self.condition:
            self.closed = True
            if self.active:
                self.active.reason = "shutdown"
                self.active.cancel.set()
            pending = [*self.alerts, *self.fifo, self.narration]
            self.alerts.clear()
            self.fifo.clear()
            self.narration = None
            self.condition.notify_all()
        self.owner.interrupt_current()
        self.thread.join(timeout=5)
        for job in pending:
            if job:
                self._discard(job)
