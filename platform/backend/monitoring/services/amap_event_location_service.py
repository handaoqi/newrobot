"""Resolve display addresses using the event's saved geographic coordinates."""

from collections import OrderedDict
from copy import deepcopy
import json
import time
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from coord_convert.transform import wgs2gcj
from django.conf import settings

from . import amap_configuration_service as configuration
from .geo_location_service import finite

_addresses = OrderedDict()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_open_address = build_opener(_NoRedirect()).open


def preferred_provider():
    status = configuration.configuration_status()
    return "amap" if status["enabled"] and status["key"] and status["security_code_configured"] else "esri"


def display_coordinates(position, provider):
    longitude, latitude = float(position["longitude"]), float(position["latitude"])
    return wgs2gcj(longitude, latitude) if provider == "amap" else (longitude, latitude)


def _text(value):
    return value.strip()[:512] if isinstance(value, str) else ""


def normalize_address(payload, position):
    if not isinstance(payload, dict):
        return {"status": "unavailable", "provider": "amap"}
    address = payload.get("regeocode") if isinstance(payload, dict) else None
    if payload.get("status") != "1" or not isinstance(address, dict):
        code = str(payload.get("infocode") or "")
        return {"status": "unavailable", "provider": "amap", "error_code": "amap_" + code if code.isdigit() else "invalid_response"}
    component = address.get("addressComponent") or {}
    number = component.get("streetNumber") or {}
    street = number if isinstance(number, dict) else {}
    result = {"status": "valid", "provider": "amap", "queried_at": time.time(),
              "coordinate_system": "WGS84", "latitude": float(position["latitude"]),
              "longitude": float(position["longitude"]), "formatted_address": _text(address.get("formattedAddress")) or _text(address.get("formatted_address")),
              "country": _text(component.get("country")), "province": _text(component.get("province")),
              "city": _text(component.get("city")) or _text(component.get("province")),
              "district": _text(component.get("district")), "township": _text(component.get("township")),
              "road": _text(component.get("street")) or _text(street.get("street")),
              "street_number": _text(number) or _text(street.get("number")), "units": []}
    for unit in address.get("pois") or []:
        if not isinstance(unit, dict) or not _text(unit.get("name")):
            continue
        distance = finite(unit.get("distance"))
        if distance is None or not 0 <= distance <= 500:
            continue
        result["units"].append({"id": _text(unit.get("id")), "name": _text(unit.get("name")),
                                "type": _text(unit.get("type")), "address": _text(unit.get("address")),
                                "distance_m": round(distance)})
    result["units"] = sorted(result["units"], key=lambda unit: unit["distance_m"])[:5]
    if not result["formatted_address"]:
        result["status"] = "unavailable"
    return result


def resolve_event_address(position):
    public = configuration.public_configuration()["amap"]
    if not public["enabled"] or not public["key"]:
        return {"status": "unavailable", "provider": "amap"}
    identity = (public["key"], round(float(position["latitude"]), 6), round(float(position["longitude"]), 6))
    now = time.monotonic()
    cached = _addresses.get(identity)
    if cached and cached[0] > now:
        _addresses.move_to_end(identity)
        return deepcopy(cached[1])
    longitude, latitude = display_coordinates(position, "amap")
    params = {"key": public["key"], "jscode": configuration.security_code(),
              "location": f"{longitude:.7f},{latitude:.7f}", "extensions": "all", "radius": 500,
              "language": "zh_cn", "platform": "JS", "s": "rsv3", "logversion": "2.0",
              "sdkversion": "2.0", "appname": settings.PUBLIC_BASE_URL or "http://localhost",
              "callback": "roamerx_event_address"}
    request = Request("https://restapi.amap.com/v3/geocode/regeo?" + urlencode(params),
                      headers={"User-Agent": "RoamerX-Event-Location/1.0", "Accept-Encoding": "identity",
                               "Referer": settings.PUBLIC_BASE_URL or "http://localhost"})
    try:
        with _open_address(request, timeout=8) as response:
            body = response.read(1024 * 1024 + 1)
        if len(body) > 1024 * 1024:
            raise ValueError("address response exceeds size limit")
        body = body.strip()
        prefix = b"roamerx_event_address("
        if body.startswith(prefix):
            body = body.removesuffix(b";")
            if not body.endswith(b")"):
                raise ValueError("invalid address callback")
            body = body[len(prefix):-1]
        value = normalize_address(json.loads(body), position)
    except Exception:
        # Request exceptions can contain the credential-bearing URL.
        value = {"status": "unavailable", "provider": "amap"}
    _addresses[identity] = (now + (3600 if value["status"] == "valid" else 60), deepcopy(value))
    while len(_addresses) > 128:
        _addresses.popitem(last=False)
    return value


def event_address_description(context, position, address):
    if address.get("status") != "valid":
        return ""
    navigation = context.get("navigation_description")
    if navigation is None and not context.get("geo_description"):
        navigation = context.get("location_description")
    parts = [_text(navigation), "附近参考地址：" + address["formatted_address"]]
    street = " ".join(filter(None, (address.get("road"), address.get("street_number"))))
    if street:
        parts.append(street)
    units = address.get("units") or []
    if units:
        parts.append("周边参考地点：" + "、".join(f"{unit['name']}（约{unit['distance_m']}米）" for unit in units[:3]))
    accuracy = finite(position.get("accuracy_m")) or finite(position.get("anchor_accuracy_m"))
    if accuracy and accuracy > 0:
        parts.append(f"定位参考精度约{accuracy:g}米")
    if position.get("status") == "historical":
        parts.append("历史参考位置")
    parts.append("地址来源：高德逆地理编码")
    return "；".join(filter(None, parts))[:2000]
