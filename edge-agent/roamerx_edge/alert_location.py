"""Freeze navigation and RTK evidence before an alert changes task state."""

from __future__ import annotations

from datetime import datetime, timezone
from copy import deepcopy
import logging
import math
import time

from .geo_location import coordinate_key, geographic_location_description

LOGGER = logging.getLogger(__name__)
ACTIVE_STATES = {"accepted", "running", "pausing", "paused", "resuming", "interrupted"}


def _number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _stamp(value):
    number = _number(value)
    if number is not None:
        return number
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _waypoint(point, index):
    if not isinstance(point, dict):
        return None
    x, y = _number(point.get("x")), _number(point.get("y"))
    if x is None or y is None:
        return None
    return {
        "index": index, "waypoint_id": str(point.get("waypoint_id") or ""),
        "name": str(point.get("name") or f"航点 {point.get('map_point_number') or index + 1}"),
        "x": x, "y": y,
    }


def capture_alert_location(telemetry, task_executor, *, now=None) -> dict:
    # Evidence must never prevent the motion-stop/alert path from completing.
    try:
        return _capture(telemetry, task_executor, time.time() if now is None else now)
    except Exception:
        LOGGER.warning("unable to capture alert location", exc_info=True)
        return {}


def _capture(telemetry, task_executor, now):
    if telemetry is None:
        return {}
    diagnostics = telemetry.localization_diagnostics()
    context = task_executor.context
    navigating = bool(context and getattr(context, "state", "") in ACTIVE_STATES)
    route = getattr(context, "route_snapshot", {}) or {}
    map_info = dict(route.get("map") or {}) if navigating else {}
    points = route.get("waypoints") or []
    start_index, end_index = 0, len(points)
    segments = getattr(task_executor, "_segments", [])
    segment_index = getattr(context, "current_segment_index", 0)
    if navigating and segments and 0 <= segment_index < len(segments):
        active = segments[segment_index]
        map_info = dict(active.submap or map_info)
        start_index, end_index = active.start_index, active.end_index
    robot = telemetry.robot
    result = {
        "captured_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "navigating": navigating,
        "map_id": str(map_info.get("map_id") or robot.current_map_id or ""),
        "map_version": str(map_info.get("map_version") or robot.current_map_version or ""),
        "map_name": str(map_info.get("map_name") or map_info.get("name") or ""),
        "route_name": str(route.get("route_name") or "") if navigating else "",
    }
    raw_pose = diagnostics.get("raw_pose") or {}
    geo_snapshot = {}
    if getattr(telemetry, "geo_tracker", None) is not None:
        geo_snapshot = telemetry.update_geo_location()
        result["geo_location"] = deepcopy(geo_snapshot.get("selected"))
        place = geo_snapshot.get("description") or {}
        if place.get("status") == "valid" and place.get("coordinate_key") == coordinate_key(result["geo_location"]):
            result["geo_description"] = deepcopy(place)
    stamp = _stamp(raw_pose.get("sampled_at"))
    x, y = _number(raw_pose.get("x")), _number(raw_pose.get("y"))
    fresh_pose = (stamp is not None and -1 <= now - stamp <= 3
                  and x is not None and y is not None
                  and raw_pose.get("localization_status") in {"normal", "degraded"})
    description = [result["map_name"], result["route_name"]] if navigating else []
    if fresh_pose:
        result["pose"] = {"x": x, "y": y, "yaw": _number(raw_pose.get("yaw")),
                          "frame_id": "map", "sampled_at": raw_pose.get("sampled_at")}
    if navigating and fresh_pose:
        candidates = [point for index in range(start_index, min(end_index, len(points)))
                      if (point := _waypoint(points[index], index)) is not None]
        if candidates:
            nearest = min(candidates, key=lambda point: math.hypot(x - point["x"], y - point["y"]))
            nearest["distance_m"] = round(math.hypot(x - nearest["x"], y - nearest["y"]), 2)
            result["nearest_waypoint"] = nearest
            description.append(f"距{nearest['name']} {nearest['distance_m']:.1f} 米")
        index = getattr(context, "current_waypoint_index", 0)
        result["waypoint_index"] = index
        # Use the dispatched target: crossing/returning segments may overlap.
        if start_index < index < min(end_index, len(points)):
            a, b = _waypoint(points[index - 1], index - 1), _waypoint(points[index], index)
            if a and b:
                dx, dy = b["x"] - a["x"], b["y"] - a["y"]
                length = math.hypot(dx, dy)
                if length > 0.001:
                    ratio = max(0, min(1, ((x - a["x"]) * dx + (y - a["y"]) * dy) / length**2))
                    off_route = math.hypot(x - a["x"] - ratio * dx, y - a["y"] - ratio * dy)
                    result["segment"] = {
                        "start": a, "end": b, "length_m": round(length, 2),
                        "along_m": round(ratio * length, 2), "remaining_m": round((1 - ratio) * length, 2),
                        "cross_track_m": round(off_route, 2), "progress_percent": round(ratio * 100, 1),
                    }
                    description.append(f"{a['name']}至{b['name']}航段，沿线已行 {ratio * length:.1f} 米 / {length:.1f} 米，距航线 {off_route:.1f} 米")
    result["navigation_description"] = "；".join(part for part in description if part)
    result["geo_location_description"] = geographic_location_description(result.get("geo_location"), geo_snapshot.get("description"))
    result["location_description"] = "；".join(part for part in (
        result["navigation_description"], result["geo_location_description"]) if part)[:2000]
    raw_rtk = diagnostics.get("raw_rtk") or {}
    lat, lon = _number(raw_rtk.get("latitude")), _number(raw_rtk.get("longitude"))
    received = _stamp(raw_rtk.get("received_at", raw_rtk.get("received_at_unix")))
    reported_age = _number(raw_rtk.get("sample_age_seconds"))
    age = (max(0, now - received) + max(0, reported_age or 0)) if received is not None else None
    if (lat is not None and lon is not None and -85.05112878 <= lat <= 85.05112878
            and -180 <= lon <= 180 and received is not None and received <= now + 1
            and age is not None and age <= 3
            and raw_rtk.get("measurement_time_valid") is not False
            and raw_rtk.get("quality") in {"fixed", "float", "standalone"}
            and _number(raw_rtk.get("fix_status")) != -1):
        result["rtk"] = {
            "latitude": lat, "longitude": lon, "altitude": _number(raw_rtk.get("altitude")),
            "quality": raw_rtk["quality"], "coordinate_system": "WGS84",
            "sample_age_seconds": round(age, 3), "received_at": received,
            "measurement_stamp": _number(raw_rtk.get("measurement_stamp")),
        }
    return result
