"""Geographic display evidence and versioned calibration, independent of navigation."""

from copy import deepcopy
import hashlib
import math
import uuid

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ..models import MapData, MapDisplayGeoreference

EARTH_RADIUS_M = 6378137.0
SOURCE_NAMES = {"rtk", "slam", "module_gnss", "standalone_gnss", "cellular_imu", "cellular"}


def finite(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def stamp(value):
    result = finite(value)
    if result is not None:
        return result
    try:
        parsed = parse_datetime(str(value))
        return parsed.timestamp() if parsed and timezone.is_aware(parsed) else None
    except (ValueError, TypeError, OverflowError):
        return None


def valid_position(value):
    if not isinstance(value, dict) or value.get("coordinate_system") != "WGS84":
        return False
    lat, lon = finite(value.get("latitude")), finite(value.get("longitude"))
    return lat is not None and lon is not None and -85.05112878 <= lat <= 85.05112878 and -180 <= lon <= 180


def normalize_position(value, now):
    result = deepcopy(value) if isinstance(value, dict) else {"status": "unavailable"}
    if not valid_position(result) or result.get("source") not in SOURCE_NAMES:
        result.pop("latitude", None)
        result.pop("longitude", None)
        if result.get("status") in {"valid", "historical", "stale"}:
            result["status"] = "unavailable"
        return result
    sampled = stamp(result.get("sampled_at"))
    if sampled is None or sampled > now + 1:
        return {"status": "unavailable", "source": result.get("source")}
    result["sampled_at"] = sampled
    result["age_seconds"] = round(max(0, now - sampled), 3)
    if result["age_seconds"] > (30 if result["source"] == "cellular" else 3) or result.get("status") != "valid":
        result["status"] = "historical"
    accuracy = finite(result.get("accuracy_m"))
    result["accuracy_m"] = accuracy if accuracy is not None and accuracy > 0 else None
    return result


def location_for_status(latest):
    now = timezone.now().timestamp()
    raw = (latest.raw_payload or {}) if latest else {}
    network = raw.get("network") or {}
    geo = deepcopy(raw.get("geo_location") or {})
    sources = geo.setdefault("sources", {})
    sources.setdefault("module_gnss", {"status": "not_verified", "source": "module_gnss"})
    sources.setdefault("cellular", {"status": "no_free_resolver", "source": "cellular"})
    if not geo.get("selected"):
        rtk = (raw.get("localization") or {}).get("raw_rtk") or {}
        received = stamp(rtk.get("received_at"))
        age = finite(rtk.get("sample_age_seconds"))
        if (received is not None and age is not None and age >= 0 and rtk.get("quality") in {"fixed", "float", "standalone"}
                and rtk.get("fix_status") != -1 and rtk.get("measurement_time_valid") is not False):
            source = "standalone_gnss" if rtk["quality"] == "standalone" else "rtk"
            point = {**rtk, "source": source, "coordinate_system": "WGS84", "sampled_at": received - age, "status": "valid"}
            sources[source] = point
            geo["selected"] = point
    geo["sources"] = {key: normalize_position(value, now) for key, value in sources.items()}
    geo["selected"] = normalize_position(geo.get("selected"), now)
    geo.setdefault("module", network.get("module_capabilities") or {
        "model": network.get("modem") or "Quectel RG255AA-CN", "gnss": "not_verified", "builtin_lbs": "not_verified"})
    geo.setdefault("cells", network.get("cells") or [])
    geo.setdefault("cells_sampled_at", network.get("sampled_at"))
    geo["enabled"] = getattr(settings, "GEO_LOCATION_ENABLED", True)
    return geo


def reference_for_robot(robot):
    saved = MapDisplayGeoreference.objects.filter(
        map_data_id=robot.current_map_id if str(robot.current_map_id).isdigit() else None,
        map_data__robot=robot, map_version=robot.current_map_version,
    ).first()
    if saved:
        return deepcopy(saved.reference) if saved.enabled else {"available": False}
    if not str(robot.current_map_id).isdigit():
        return {"available": False}
    map_data = MapData.objects.filter(pk=robot.current_map_id, robot=robot, coordinate_mode="rtk_fixed").first()
    if map_data:
        from .map_scene_service import _description, _scene_geo_reference
        description = _description(map_data)
        reference = _scene_geo_reference(description)
        if reference.get("available") and reference.get("datum") == "WGS84":
            revision = hashlib.sha256(str(description.get("gnss_origin_yaml")).encode()).hexdigest()[:16]
            return {**reference, "map_id": str(map_data.pk), "map_version": robot.current_map_version,
                    "calibration_version": "locked-origin-" + revision, "coordinate_system": "WGS84"}
    return {"available": False}


def fit_reference(anchors, map_id, map_version):
    if not isinstance(anchors, list) or not 3 <= len(anchors) <= 100:
        raise ValueError("至少需要 3 个控制点，最多 100 个")
    points = []
    for anchor in anchors:
        if not isinstance(anchor, dict):
            raise ValueError("控制点格式错误")
        point = {key: finite(anchor.get(key)) for key in ("x", "y", "latitude", "longitude")}
        if any(value is None for value in point.values()) or not valid_position({**point, "coordinate_system": "WGS84"}):
            raise ValueError("控制点需要有效的地图米制坐标和 WGS84 经纬度")
        points.append(point)
    n = len(points)
    latitude = sum(p["latitude"] for p in points) / n
    longitude = points[0]["longitude"]
    xy = [(p["x"], p["y"]) for p in points]
    en = [(math.radians((p["longitude"] - longitude + 180) % 360 - 180) * EARTH_RADIUS_M * math.cos(math.radians(latitude)),
           math.radians(p["latitude"] - latitude) * EARTH_RADIUS_M) for p in points]
    if any(math.hypot(e, north) > 20000 for e, north in en):
        raise ValueError("控制点超出局部地图 20 千米范围")
    mx, my = sum(p[0] for p in xy) / n, sum(p[1] for p in xy) / n
    me, mn = sum(p[0] for p in en) / n, sum(p[1] for p in en) / n
    centered = [(x - mx, y - my, e - me, north - mn) for (x, y), (e, north) in zip(xy, en)]
    xx = sum(x*x for x, y, e, north in centered)
    yy = sum(y*y for x, y, e, north in centered)
    cross = sum(x*y for x, y, e, north in centered)
    if xx + yy < 1 or xx*yy - cross*cross <= 0.0001 * (xx + yy)**2:
        raise ValueError("控制点过于集中或共线，请选择分散的非共线控制点")
    angle = math.atan2(sum(e*y - north*x for x, y, e, north in centered),
                       sum(e*x + north*y for x, y, e, north in centered))
    cosine, sine = math.cos(angle), math.sin(angle)
    offset_x = mx - cosine*me + sine*mn
    offset_y = my - sine*me - cosine*mn
    residuals = [math.hypot(cosine*e - sine*north + offset_x - x,
                            sine*e + cosine*north + offset_y - y) for (x, y), (e, north) in zip(xy, en)]
    if max(residuals) > 5:
        raise ValueError("控制点最大拟合残差超过 5 米")
    return {"available": True, "map_id": str(map_id), "map_version": map_version,
            "calibration_version": str(uuid.uuid4()), "coordinate_system": "WGS84",
            "origin_latitude": latitude, "origin_longitude": longitude,
            "map_offset_x": offset_x, "map_offset_y": offset_y, "enu_to_map_yaw": angle,
            "max_residual_m": max(residuals), "rms_residual_m": math.sqrt(sum(r*r for r in residuals)/n),
            "accuracy_m": None, "anchors": points, "saved_at": timezone.now().isoformat()}
