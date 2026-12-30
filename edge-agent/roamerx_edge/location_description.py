"""Cached administrative place names for geographic display positions."""

from collections import OrderedDict
from copy import deepcopy
import time
import math

import requests

from .geo_location import EARTH_RADIUS_M, coordinate_key


def google_place(payload):
    if not isinstance(payload, dict):
        raise ValueError("invalid geocoding response")
    status = payload.get("status")
    if status != "OK":
        return {"status": {"ZERO_RESULTS": "not_found", "REQUEST_DENIED": "authentication_required",
                           "OVER_QUERY_LIMIT": "quota_exceeded"}.get(status, "lookup_failed")}
    results = payload.get("results") or []
    if not results or not isinstance(results[0], dict):
        raise ValueError("missing geocoding result")
    components = {}
    for part in results[0].get("address_components") or []:
        if not isinstance(part, dict):
            continue
        for kind in part.get("types") or []:
            components[kind] = part
    def name(kind):
        value = components.get(kind, {}).get("long_name")
        return value.strip()[:128] if isinstance(value, str) else ""
    country = name("country")
    city = (name("locality") or name("postal_town") or name("administrative_area_level_2")
            or name("administrative_area_level_1"))
    if not country or not city:
        return {"status": "not_found"}
    units = []
    for result in results:
        if not isinstance(result, dict) or not set(result.get("types") or []) & {"premise", "establishment", "point_of_interest"}:
            continue
        parts = result.get("address_components") or []
        unit_name = next((part.get("long_name") for part in parts if isinstance(part, dict)
            and set(part.get("types") or []) & {"premise", "establishment", "point_of_interest"}), None)
        location = (result.get("geometry") or {}).get("location") or {}
        lat, lon = location.get("lat"), location.get("lng")
        if (not isinstance(unit_name, str) or not unit_name.strip() or isinstance(lat, bool) or isinstance(lon, bool)
                or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float))
                or not math.isfinite(lat) or not math.isfinite(lon) or abs(lat) > 85.05112878 or abs(lon) > 180):
            continue
        units.append({"id": str(result.get("place_id") or unit_name), "name": unit_name[:256],
                      "address": str(result.get("formatted_address") or "")[:512],
                      "latitude": lat, "longitude": lon, "type": "地址服务返回的单位或建筑"})
    address = results[0].get("formatted_address")
    return {"status": "valid", "country": country, "city": city,
            "country_code": components.get("country", {}).get("short_name", ""),
            "region": name("administrative_area_level_1"),
            "district": name("sublocality_level_1") or name("sublocality"),
            "township": name("sublocality_level_2") or name("neighborhood"),
            "road": name("route"), "street_number": name("street_number"),
            "formatted_address": address.strip()[:512] if isinstance(address, str) else "",
            "units": units[:5]}


class GoogleLocationDescriptionResolver:
    def __init__(self, config, session=None, clock=time.monotonic, store=None):
        self.config = config
        self.session = session or requests.Session()
        self.clock = clock
        self.cache = OrderedDict()
        self.next_request = 0.0
        self._credential = None
        self.store = store
        saved = store.get_metadata("geo_location.description.v1") if store else None
        self.saved = saved if isinstance(saved, dict) else {}
        for identity, value in list(self.saved.items())[-128:]:
            if isinstance(value, dict) and value.get("status") == "valid":
                remaining = value.get("queried_at", 0) + 3600 - time.time()
                if remaining > 0:
                    self.cache[identity] = (self.clock() + remaining, value)

    def resolve(self, point, key_reader):
        if not self.config.location_description_enabled or self.config.cellular_location_provider != "google":
            return {"status": "disabled"}
        identity = coordinate_key(point)
        if identity is None:
            return {"status": "unavailable"}
        try:
            key = key_reader()
        except (OSError, UnicodeError):
            return {"status": "credential_unreadable", "coordinate_key": identity}
        if not key:
            return {"status": "credentials_required", "coordinate_key": identity}
        if self._credential is not None and self._credential != key:
            self.cache.clear()
        self._credential = key
        clock = self.clock()
        cached = self.cache.get(identity)
        if cached and clock < cached[0]:
            self.cache.move_to_end(identity)
            return deepcopy(cached[1])
        if clock < self.next_request:
            return {"status": "pending", "coordinate_key": identity}
        self.next_request = clock + 600
        result = {"provider": "google", "coordinate_key": identity}
        try:
            options = {"timeout": min(10, max(0.2, self.config.cellular_location_timeout_seconds)),
                       "allow_redirects": False}
            if self.config.cellular_location_proxy_url:
                options["proxies"] = {"https": self.config.cellular_location_proxy_url}
            response = self.session.get("https://maps.googleapis.com/maps/api/geocode/json", params={
                "latlng": f"{point['latitude']},{point['longitude']}", "language": "zh-CN", "key": key,
            }, **options)
            if response.status_code in {401, 403}:
                result["status"] = "authentication_required"
            elif response.status_code == 429:
                result["status"] = "quota_exceeded"
            elif response.status_code != 200:
                result["status"] = "lookup_failed"
            else:
                result.update(google_place(response.json()))
        except requests.exceptions.JSONDecodeError:
            result["status"] = "invalid_response"
        except requests.RequestException:
            result["status"] = "network_error"
        except (ValueError, TypeError):
            result["status"] = "invalid_response"
        if result.get("status") == "network_error" and self.saved.get(identity, {}).get("status") == "valid":
            result = {**deepcopy(self.saved[identity]), "stale": True, "refresh_error": "network_error"}
        else:
            result["queried_at"] = time.time()
        result["latitude"], result["longitude"] = point["latitude"], point["longitude"]
        nearby, seen = [], set()
        for unit in result.get("units", []):
            north = math.radians(unit["latitude"] - point["latitude"]) * EARTH_RADIUS_M
            east = math.radians((unit["longitude"] - point["longitude"] + 180) % 360 - 180) * EARTH_RADIUS_M * math.cos(math.radians(point["latitude"]))
            distance = math.hypot(east, north)
            if distance <= 500 and unit["id"] not in seen:
                nearby.append({**unit, "distance_m": round(distance)})
                seen.add(unit["id"])
        result["units"] = sorted(nearby, key=lambda unit: unit["distance_m"])[:5]
        ttl = 3600 if result.get("status") == "valid" and not result.get("stale") else 600
        self.cache[identity] = (clock + ttl, result)
        if self.store and result.get("status") == "valid" and not result.get("stale"):
            self.saved[identity] = deepcopy(result)
            while len(self.saved) > 128:
                del self.saved[next(iter(self.saved))]
            self.store.set_metadata("geo_location.description.v1", self.saved)
        while len(self.cache) > 128:
            self.cache.popitem(last=False)
        return deepcopy(result)
