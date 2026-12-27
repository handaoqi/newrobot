from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from uuid import uuid4

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

from .object_classes import VEHICLE_CLASSES


BBoxTuple = tuple[int, int, int, int]


@dataclass
class TrackingDetection:
    bbox: BBoxTuple
    label: str
    confidence: float
    appearance: object = None


@dataclass
class TrackedObject:
    track_id: str
    bbox: BBoxTuple
    label: str
    confidence: float
    first_seen_at: float
    last_seen_at: float


class IoUTracker:
    """Camera-compensated Kalman tracks with globally one-to-one association."""

    def __init__(
        self,
        *,
        iou_threshold: float = 0.3,
        track_ttl_seconds: float = 30.0,
    ) -> None:
        self.iou_threshold = iou_threshold
        self.track_ttl_seconds = track_ttl_seconds
        self._tracks: dict[str, TrackedObject] = {}
        self._next_id = 1
        self._session = uuid4().hex[:12]
        self._filters = {}
        self._votes = {}
        self._predicted_at = {}
        self._appearance = {}

    def update(self, detections: list[TrackingDetection], now: float | None = None, camera_transform=None) -> list[TrackedObject]:
        now = time.monotonic() if now is None else now
        self._expire_old_tracks(now)
        tracks = list(self._tracks.values())
        for track in tracks:
            kalman = self._filters[track.track_id]
            if camera_transform is not None:
                x, y, w, h = track.bbox
                corners = np.array([[x, y], [x+w, y], [x, y+h], [x+w, y+h]], dtype=float)
                warped = corners @ camera_transform[:, :2].T + camera_transform[:, 2]
                low, high = warped.min(axis=0), warped.max(axis=0)
                track.bbox = (*low, *(high - low))
                kalman.statePost[:2, 0] = camera_transform[:, :2] @ kalman.statePost[:2, 0] + camera_transform[:, 2]
                kalman.statePost[2:, 0] = camera_transform[:, :2] @ kalman.statePost[2:, 0]
            dt = max(0.001, now - self._predicted_at[track.track_id])
            kalman.transitionMatrix = np.array([[1, 0, dt, 0], [0, 1, 0, dt], [0, 0, 1, 0], [0, 0, 0, 1]], np.float32)
            center = kalman.predict()[:2, 0]
            _, _, w, h = track.bbox
            track.bbox = (float(center[0] - w/2), float(center[1] - h/2), w, h)
            self._predicted_at[track.track_id] = now
        costs = np.full((len(tracks), len(detections)), 1e6)
        for i, track in enumerate(tracks):
            for j, detection in enumerate(detections):
                compatible = track.label == detection.label or (track.label in VEHICLE_CLASSES and detection.label in VEHICLE_CLASSES)
                iou = bbox_iou(track.bbox, detection.bbox)
                appearance = 0.0
                if detection.appearance is not None and self._appearance.get(track.track_id) is not None:
                    appearance = cv2.compareHist(self._appearance[track.track_id], detection.appearance, cv2.HISTCMP_BHATTACHARYYA)
                if compatible and iou >= self.iou_threshold and appearance <= 0.6:
                    costs[i, j] = 1 - iou + appearance * 0.2
        assigned = {}
        if costs.size:
            rows, columns = linear_sum_assignment(costs)
            assigned = {j: tracks[i] for i, j in zip(rows, columns) if costs[i, j] < 1e6}
        matches = []
        for j, detection in enumerate(detections):
            track = assigned.get(j)
            if track is None:
                track = self._create_track(detection, now)
            else:
                x, y, w, h = detection.bbox
                self._filters[track.track_id].correct(np.array([[x+w/2], [y+h/2]], np.float32))
                track.bbox, track.confidence, track.last_seen_at = detection.bbox, detection.confidence, now
                if detection.appearance is not None:
                    self._appearance[track.track_id] = detection.appearance
                votes = self._votes[track.track_id]
                votes.append((detection.label, detection.confidence))
                scores = {label: sum(conf for name, conf in votes if name == label) for label, _ in votes}
                winner = max(scores, key=scores.get)
                if sum(name == winner for name, _ in votes) >= 3:
                    track.label = winner
            matches.append(track)
        return matches

    def _create_track(self, detection: TrackingDetection, now: float) -> TrackedObject:
        track_id = f"{detection.label}-{self._session}-{self._next_id:06d}"
        self._next_id += 1
        track = TrackedObject(
            track_id=track_id,
            bbox=detection.bbox,
            label=detection.label,
            confidence=detection.confidence,
            first_seen_at=now,
            last_seen_at=now,
        )
        self._tracks[track_id] = track
        kalman = cv2.KalmanFilter(4, 2)
        x, y, w, h = detection.bbox
        kalman.statePost = np.array([[x+w/2], [y+h/2], [0], [0]], np.float32)
        kalman.measurementMatrix = np.eye(2, 4, dtype=np.float32)
        kalman.processNoiseCov = np.eye(4, dtype=np.float32) * 0.1
        kalman.measurementNoiseCov = np.eye(2, dtype=np.float32)
        kalman.errorCovPost = np.eye(4, dtype=np.float32)
        self._filters[track_id], self._predicted_at[track_id] = kalman, now
        self._appearance[track_id] = detection.appearance
        self._votes[track_id] = deque([(detection.label, detection.confidence)], maxlen=8)
        return track

    def _expire_old_tracks(self, now: float) -> None:
        expired = [
            track_id
            for track_id, track in self._tracks.items()
            if now - track.last_seen_at > self.track_ttl_seconds
        ]
        for track_id in expired:
            self._tracks.pop(track_id, None)
            self._filters.pop(track_id, None)
            self._votes.pop(track_id, None)
            self._predicted_at.pop(track_id, None)
            self._appearance.pop(track_id, None)


def bbox_iou(first: BBoxTuple, second: BBoxTuple) -> float:
    first_x1, first_y1, first_w, first_h = first
    second_x1, second_y1, second_w, second_h = second
    first_x2 = first_x1 + first_w
    first_y2 = first_y1 + first_h
    second_x2 = second_x1 + second_w
    second_y2 = second_y1 + second_h

    inter_x1 = max(first_x1, second_x1)
    inter_y1 = max(first_y1, second_y1)
    inter_x2 = min(first_x2, second_x2)
    inter_y2 = min(first_y2, second_y2)
    inter_w = max(0, inter_x2 - inter_x1)
    inter_h = max(0, inter_y2 - inter_y1)
    intersection = inter_w * inter_h
    if intersection <= 0:
        return 0.0

    first_area = max(0, first_w) * max(0, first_h)
    second_area = max(0, second_w) * max(0, second_h)
    union = first_area + second_area - intersection
    if union <= 0:
        return 0.0
    return intersection / union
