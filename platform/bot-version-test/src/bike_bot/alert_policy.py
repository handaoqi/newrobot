from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from uuid import uuid4


@dataclass
class _Target:
    hits: deque = field(default_factory=deque)
    last_frame: int = -1
    last_observed: float = 0.0
    last_alert: float | None = None
    sequence: int = 0


class VehicleAlertPolicy:
    """Count distinct source frames per physical track, never per whole scene."""

    def __init__(self, *, confirm_frames=3, window_seconds=3.0, repeat_seconds=300.0, track_ttl_seconds=30.0):
        self.confirm_frames = max(1, int(confirm_frames))
        self.window_seconds = max(0.1, float(window_seconds))
        self.repeat_seconds = max(0.0, float(repeat_seconds))
        self.track_ttl_seconds = float(track_ttl_seconds)
        self.targets: dict[str, _Target] = {}

    def observe(self, track_id: str, frame_id: int, now: float) -> dict | None:
        target = self.targets.setdefault(track_id, _Target())
        if frame_id <= target.last_frame or now < target.last_observed:
            return None
        target.last_frame, target.last_observed = frame_id, now
        while target.hits and target.hits[0] < now - self.window_seconds:
            target.hits.popleft()
        target.hits.append(now)
        if len(target.hits) < self.confirm_frames:
            return None
        if target.last_alert is not None and now - target.last_alert < self.repeat_seconds:
            return None
        target.last_alert = now
        target.sequence += 1
        return {"alert_instance_id": str(uuid4()), "confirmed_frames": len(target.hits),
                "confirmation_window_seconds": self.window_seconds, "reminder_sequence": target.sequence}

    def expire(self, now: float):
        self.targets = {key: value for key, value in self.targets.items()
                        if now - value.last_observed <= self.track_ttl_seconds}

    def retry_enqueue(self, track_id: str):
        target = self.targets.get(track_id)
        if target:
            target.last_alert = None
            target.sequence = max(0, target.sequence - 1)
