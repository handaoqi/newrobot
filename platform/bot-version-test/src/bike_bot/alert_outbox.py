from __future__ import annotations

import json
import logging
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
import os
from datetime import datetime, timezone

import cv2

from .models import BoundingBox, DetectionPayload


LOGGER = logging.getLogger(__name__)


class VehicleAlertOutbox:
    """Durable evidence and retry IDs; only its worker performs network I/O."""

    def __init__(self, client, path: Path, max_pending=500):
        self.client, self.path, self.max_pending = client, Path(path), max_pending
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE IF NOT EXISTS vehicle_alerts ("
                               "id TEXT PRIMARY KEY, detection TEXT NOT NULL, jpeg BLOB NOT NULL, "
                               "attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0)")

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=2)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def enqueue(self, event):
        if event.detection.navigation_context is None:
            event.detection.navigation_context = self._capture_location()
        ok, encoded = cv2.imencode('.jpg', event.frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if not ok:
            raise RuntimeError("vehicle evidence JPEG encoding failed")
        detection = event.detection.to_dict()
        with self._connect() as connection:
            if connection.execute('SELECT 1 FROM vehicle_alerts WHERE id=?', (detection['alert_instance_id'],)).fetchone():
                return
            if connection.execute('SELECT COUNT(*) FROM vehicle_alerts').fetchone()[0] >= self.max_pending:
                raise RuntimeError("vehicle alert outbox is full")
            connection.execute('INSERT OR IGNORE INTO vehicle_alerts(id,detection,jpeg) VALUES (?,?,?)',
                               (detection['alert_instance_id'], json.dumps(detection), encoded.tobytes()))

    @staticmethod
    def _capture_location():
        path = Path(os.getenv("ROAMERX_GEO_LOCATION_PATH", "/home/dogrobot/runtime/nx-edge/data/edge-agent/geo-location.json"))
        now = time.time()
        try:
            raw = json.loads(path.read_text())
            if not -1 <= now - float(raw["sampled_at"]) <= 3:
                return {}
            result = {"captured_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    "map_id": raw.get("map_id"), "map_version": raw.get("map_version"),
                    "pose": raw.get("pose"), "geo_location": raw.get("selected")}
            point = raw.get("selected") if isinstance(raw.get("selected"), dict) else {}
            description = raw.get("description") if isinstance(raw.get("description"), dict) else {}
            key = f"{float(point['latitude']):.3f},{float(point['longitude']):.3f}" if point.get("latitude") is not None and point.get("longitude") is not None else None
            if key and description.get("status") == "valid" and description.get("coordinate_key") == key:
                result["geo_description"] = description
                result["navigation_description"] = ""
                text = raw.get("location_description") or ("附近参考地址：" + str(description.get("formatted_address") or ""))
                result["geo_location_description"] = str(text)[:2000]
                result["location_description"] = result["geo_location_description"]
            return result
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def deliver_once(self, now=None):
        now = time.time() if now is None else now
        with self._connect() as connection:
            row = connection.execute('SELECT id,detection,jpeg,attempts FROM vehicle_alerts '
                                     'WHERE retry_at<=? ORDER BY rowid LIMIT 1', (now,)).fetchone()
        if row is None:
            return False
        instance, payload, jpeg, attempts = row
        path = None
        success = False
        try:
            data = json.loads(payload)
            if data.get('bbox'):
                data['bbox'] = BoundingBox(**data['bbox'])
            detection = DetectionPayload(**data)
            with tempfile.NamedTemporaryFile(suffix='.jpg', prefix='vehicle-evidence-',
                                             dir=self.path.parent, delete=False) as file:
                file.write(jpeg)
                path = Path(file.name)
            detection.local_snapshot_path = str(path)
            success = self.client.send(detections=[detection], require_media=True)
        except Exception:
            LOGGER.exception("vehicle alert delivery failed instance=%s", instance)
        finally:
            if path is not None:
                path.unlink(missing_ok=True)
        with self._connect() as connection:
            if success:
                connection.execute('DELETE FROM vehicle_alerts WHERE id=?', (instance,))
            else:
                connection.execute('UPDATE vehicle_alerts SET attempts=attempts+1,retry_at=? WHERE id=?',
                                   (now + min(60, 2 ** min(attempts, 6)), instance))
        LOGGER.info("vehicle alert delivery instance=%s accepted=%s attempts=%d", instance, success, attempts+1)
        return True

    def run(self, stop_event):
        while not stop_event.is_set():
            try:
                if not self.deliver_once():
                    stop_event.wait(0.25)
            except Exception:
                LOGGER.exception("vehicle alert outbox worker failed")
                stop_event.wait(1)
