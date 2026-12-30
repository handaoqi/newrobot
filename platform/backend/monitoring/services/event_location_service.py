"""Store event-time location evidence, independently of scene camera media."""

from __future__ import annotations

from copy import deepcopy
from datetime import timezone as datetime_timezone
import math

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ..models import RobotStatusLatest
from .geo_location_service import finite, normalize_position, valid_position


def _time(value):
    try:
        parsed = value if hasattr(value, "timestamp") else parse_datetime(str(value))
        if parsed and timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, datetime_timezone.utc)
        return parsed
    except (ValueError, TypeError):
        return None


def valid_rtk(rtk: dict) -> bool:
    try:
        lat, lon = float(rtk["latitude"]), float(rtk["longitude"])
        age = float(rtk["sample_age_seconds"])
        return (math.isfinite(lat) and math.isfinite(lon) and math.isfinite(age)
                and -85.05112878 <= lat <= 85.05112878 and -180 <= lon <= 180
                and 0 <= age <= 3 and rtk.get("quality") in {"fixed", "float", "standalone"}
                and rtk.get("coordinate_system") == "WGS84")
    except (KeyError, TypeError, ValueError):
        return False


def freeze_location(context, occurred_at) -> dict:
    if not isinstance(context, dict) or not context:
        return {}
    captured, occurred = _time(context.get("captured_at")), _time(occurred_at)
    if not captured or not occurred or abs((occurred - captured).total_seconds()) > 5:
        return {}
    result = {key: deepcopy(context[key]) for key in (
        "captured_at", "navigating", "map_id", "map_version", "map_name", "route_name",
        "pose", "waypoint_index", "nearest_waypoint", "segment", "location_description",
    ) if key in context}
    result["location_description"] = str(result.get("location_description") or "")[:2000]
    geo = normalize_position(context.get("geo_location"), captured.timestamp())
    if valid_position(geo):
        result["geo_location"] = geo
        result["satellite_map"] = {"status": "pending", "url": "", "attempts": 0, "preferred_provider": "amap", "mode": "hybrid"}
        description = context.get("geo_description")
        identity = f"{float(geo['latitude']):.3f},{float(geo['longitude']):.3f}"
        if isinstance(description, dict) and description.get("status") == "valid" and description.get("coordinate_key") == identity:
            saved = {key: str(description[key])[:512] for key in (
                "status", "coordinate_key", "provider", "country", "country_code", "city", "region", "district", "township",
                "road", "street_number", "formatted_address", "refresh_error") if isinstance(description.get(key), str)}
            saved["stale"] = description.get("stale") is True
            saved["queried_at"] = finite(description.get("queried_at"))
            saved["units"] = []
            units = description.get("units")
            for unit in units[:5] if isinstance(units, list) else []:
                if not isinstance(unit, dict) or not isinstance(unit.get("name"), str):
                    continue
                item = {key: str(unit[key])[:512] for key in ("id", "name", "type", "address") if isinstance(unit.get(key), str)}
                item["distance_m"] = finite(unit.get("distance_m"))
                saved["units"].append(item)
            result["geo_description"] = saved
            result["geo_location_description"] = str(context.get("geo_location_description") or "")[:2000]
    if "navigation_description" in context:
        result["navigation_description"] = str(context.get("navigation_description") or "")[:2000]
        result["location_description"] = "；".join(part for part in (
            result["navigation_description"], result.get("geo_location_description")) if part)[:2000]
    rtk = context.get("rtk")
    if isinstance(rtk, dict) and valid_rtk(rtk):
        try:
            received_age = captured.timestamp() - float(rtk["received_at"])
        except (KeyError, TypeError, ValueError):
            received_age = math.inf
        if -1 <= received_age <= 3:
            result["rtk"] = deepcopy(rtk)
            result["satellite_map"] = {"status": "pending", "url": "", "attempts": 0, "preferred_provider": "amap", "mode": "hybrid"}
    return result


def telemetry_event_location(robot, occurred_at) -> dict:
    """Only correlate a nearby status at ingestion, never when viewing history."""
    latest = RobotStatusLatest.objects.filter(robot=robot).first()
    occurred = _time(occurred_at)
    if not latest or not occurred or not -1 <= (occurred - latest.sampled_at).total_seconds() <= 3:
        return {}
    return freeze_location((latest.raw_payload or {}).get("alert_location"), occurred)
