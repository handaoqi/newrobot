from __future__ import annotations

import cv2
import numpy as np


class CameraMotionCompensator:
    """Estimate camera motion from background features, excluding detected objects."""

    def __init__(self):
        self.previous = self.mask = None
        self.previous_at = 0.0
        self.quality = "initializing"

    def update(self, frame, boxes, now):
        scale = min(1.0, 640 / frame.shape[1])
        gray = cv2.cvtColor(cv2.resize(frame, None, fx=scale, fy=scale), cv2.COLOR_BGR2GRAY)
        mask = np.full(gray.shape, 255, dtype=np.uint8)
        for x, y, w, h in boxes:
            cv2.rectangle(mask, (int(x * scale), int(y * scale)),
                          (int((x + w) * scale), int((y + h) * scale)), 0, -1)
        previous, previous_mask = self.previous, self.mask
        elapsed = now - self.previous_at
        self.previous, self.mask, self.previous_at = gray, mask, now
        self.quality = "insufficient_background"
        if previous is None or previous.shape != gray.shape or not 0 < elapsed <= 3:
            return None
        points = cv2.goodFeaturesToTrack(previous, maxCorners=250, qualityLevel=0.01,
                                        minDistance=8, mask=previous_mask)
        if points is None or len(points) < 20:
            return None
        moved, status, _ = cv2.calcOpticalFlowPyrLK(previous, gray, points, None,
                                                  winSize=(31, 31), maxLevel=3)
        if moved is None or status is None:
            return None
        valid = status.ravel().astype(bool)
        original, moved = points.reshape(-1, 2)[valid], moved.reshape(-1, 2)[valid]
        finite = np.isfinite(moved).all(axis=1)
        original, moved = original[finite], moved[finite]
        inside = (moved[:, 0] >= 0) & (moved[:, 0] < gray.shape[1]) & (moved[:, 1] >= 0) & (moved[:, 1] < gray.shape[0])
        original, moved = original[inside], moved[inside]
        background = mask[moved[:, 1].astype(int), moved[:, 0].astype(int)] != 0
        original, moved = original[background], moved[background]
        if len(moved) < 20:
            return None
        transform, inliers = cv2.estimateAffinePartial2D(original, moved, method=cv2.RANSAC,
                                                         ransacReprojThreshold=3)
        if transform is None or inliers is None or np.mean(inliers) < 0.6 or not np.isfinite(transform).all():
            return None
        zoom = np.linalg.norm(transform[0, :2])
        if not 0.8 <= zoom <= 1.25:
            self.quality = "large_motion"
            return None
        transform[:, 2] /= scale
        self.quality = "valid"
        return transform
