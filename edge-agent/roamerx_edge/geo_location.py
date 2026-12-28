"""Display-only geographic positions; never supplies navigation poses."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import logging
import math
from pathlib import Path
import threading
import time

EARTH_RADIUS_M = 6378137.0
SOURCES = ("rtk", "slam", "module_gnss", "standalone_gnss", "cellular")
LOGGER = logging.getLogger(__name__)


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def timestamp(value):
    numeric = number(value)
    if numeric is not None:
        return numeric
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.timestamp() if parsed.tzinfo else None
    except (ValueError, TypeError):
        return None


def position(value, source, now, ttl=3):
    raw = value if isinstance(value, dict) else {}
    lat, lon = number(raw.get("latitude")), number(raw.get("longitude"))
    sampled = timestamp(raw.get("sampled_at", raw.get("received_at")))
    result = {**raw, "source": source, "status": raw.get("status", "no_fix")}
    if (lat is None or lon is None or not -85.05112878 <= lat <= 85.05112878
            or not -180 <= lon <= 180 or raw.get("coordinate_system") != "WGS84"
            or sampled is None or sampled > now + 1
            or raw.get("status", "valid") not in {"valid", "stale", "historical"}):
        result.pop("latitude", None)
        result.pop("longitude", None)
        return result
    age = max(0, now - sampled)
    accuracy = number(raw.get("accuracy_m"))
    result.update(latitude=lat, longitude=lon, sampled_at=sampled,
                  age_seconds=round(age, 3), accuracy_m=accuracy if accuracy is not None and accuracy > 0 else None,
                  coordinate_system="WGS84", status="valid" if age <= ttl and raw.get("status", "valid") == "valid" else "stale")
    return result


def map_position(pose, reference, map_id, map_version):
    if (not reference.get("available") or str(reference.get("map_id")) != str(map_id)
            or reference.get("map_version") != map_version
            or pose.get("localization_status") != "normal"):
        return {"status": "unreferenced"}
    x, y = number(pose.get("x")), number(pose.get("y"))
    if x is None or y is None:
        return {"status": "no_fix"}
    yaw, offset_x, offset_y, latitude, longitude = [number(reference.get(key)) for key in (
        "enu_to_map_yaw", "map_offset_x", "map_offset_y", "origin_latitude", "origin_longitude")]
    if any(value is None for value in (yaw, offset_x, offset_y, latitude, longitude)) or abs(latitude) > 85.05112878 or abs(longitude) > 180:
        return {"status": "unreferenced"}
    dx, dy = x - offset_x, y - offset_y
    east, north = math.cos(yaw) * dx + math.sin(yaw) * dy, -math.sin(yaw) * dx + math.cos(yaw) * dy
    return {"latitude": latitude + math.degrees(north / EARTH_RADIUS_M),
            "longitude": longitude + math.degrees(east / (EARTH_RADIUS_M * math.cos(math.radians(latitude)))),
            "sampled_at": pose.get("sampled_at"), "coordinate_system": "WGS84",
            "accuracy_m": None, "map_id": str(map_id), "map_version": map_version,
            "calibration_version": reference.get("calibration_version"),
            "fit_residual_m": reference.get("max_residual_m")}


class LocationTracker:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self.reference = {}
        self.last = None
        self.current_source = None
        self.pending = None
        self.confirmations = 0
        self.last_confirmation = None
        self._last_persisted = 0
        self._snapshot = {}
        if self.path:
            try:
                saved = json.loads(self.path.read_text())
                candidate = saved.get("selected") if isinstance(saved, dict) else None
                if isinstance(candidate, dict) and timestamp(candidate.get("sampled_at")) is not None:
                    checked = position(candidate, candidate.get("source"), time.time(), 0)
                    if "latitude" in checked:
                        self.last = checked
                reference = saved.get("display_georeference") if isinstance(saved, dict) else None
                self.reference = reference if isinstance(reference, dict) else {}
            except (OSError, ValueError, TypeError, AttributeError):
                pass

    def set_reference(self, reference):
        with self._lock:
            self.reference = deepcopy(reference or {})

    def snapshot(self):
        with self._lock:
            return deepcopy(self._snapshot)

    def update(self, diagnostics, network, robot, now=None):
        now = time.time() if now is None else now
        with self._lock:
            raw = diagnostics.get("raw_rtk") or {}
            quality = raw.get("quality")
            rtk = {}
            age = number(raw.get("sample_age_seconds"))
            received = timestamp(raw.get("received_at"))
            if (quality in {"fixed", "float", "standalone"} and number(raw.get("fix_status")) != -1
                    and raw.get("measurement_time_valid") is not False and age is not None and age >= 0
                    and received is not None):
                rtk = {**raw, "sampled_at": received - age, "coordinate_system": "WGS84",
                       "accuracy_m": raw.get("horizontal_std_m")}
            sources = {
                "rtk": position(rtk if quality in {"fixed", "float"} else {}, "rtk", now),
                "slam": position(map_position(diagnostics.get("raw_pose") or {}, self.reference,
                                              robot.current_map_id, robot.current_map_version), "slam", now),
                "module_gnss": position(network.get("module_gnss") or {"status": "not_verified"}, "module_gnss", now),
                "standalone_gnss": position(rtk if quality == "standalone" else {}, "standalone_gnss", now),
                "cellular": position(network.get("cellular_location") or {"status": "no_free_resolver"}, "cellular", now, 30),
            }
            valid = [key for key in SOURCES if sources[key]["status"] == "valid"]
            best = valid[0] if valid else None
            if best and self.current_source in valid and SOURCES.index(best) < SOURCES.index(self.current_source):
                sample_key = (best, sources[best].get("sampled_at"))
                if self.pending != best:
                    self.pending, self.confirmations, self.last_confirmation = best, 0, None
                if sample_key != self.last_confirmation:
                    self.confirmations += 1
                    self.last_confirmation = sample_key
                if self.confirmations < 3:
                    best = self.current_source
            else:
                self.pending, self.confirmations, self.last_confirmation = None, 0, None
            if best:
                self.last = deepcopy(sources[best])
                self.current_source = best
                selected = deepcopy(self.last)
            elif self.last:
                selected = {**self.last, "status": "historical", "age_seconds": round(max(0, now - self.last["sampled_at"]), 3)}
                self.current_source = None
            else:
                selected = {"status": "unavailable", "source": None}
                self.current_source = None
            self._snapshot = {"schema_version": 1, "sampled_at": now, "selected": selected,
                              "map_id": str(robot.current_map_id), "map_version": robot.current_map_version,
                              "pose": deepcopy(diagnostics.get("raw_pose") or {}),
                              "sources": sources, "module": network.get("module_capabilities") or {
                                  "model": network.get("modem") or "Quectel RG255AA-CN",
                                  "gnss": "not_verified", "builtin_lbs": "not_verified"},
                              "cells": network.get("cells") or [], "cells_sampled_at": network.get("sampled_at"),
                              "display_georeference": deepcopy(self.reference)}
            if self.path and now - self._last_persisted >= 1:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = self.path.with_suffix(".tmp")
                    temporary.write_text(json.dumps(self._snapshot, ensure_ascii=True))
                    temporary.replace(self.path)
                except OSError:
                    LOGGER.warning("unable to persist geographic display snapshot", exc_info=True)
                self._last_persisted = now
            return deepcopy(self._snapshot)
