from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from roamerx_edge.config import TelemetryConfig
from roamerx_edge.geo_location import LocationTracker
from roamerx_edge.location_description import GoogleLocationDescriptionResolver, google_place


POINT = {"latitude": 39.9616055, "longitude": 116.3520713, "coordinate_system": "WGS84",
         "source": "cellular", "status": "valid", "sampled_at": 1000}
PAYLOAD = {"status": "OK", "results": [{"formatted_address": "China Beijing Haidian Example Road 10", "address_components": [
    {"long_name": "China", "short_name": "CN", "types": ["country", "political"]},
    {"long_name": "Beijing", "types": ["administrative_area_level_1", "political"]},
    {"long_name": "Haidian", "types": ["sublocality_level_1", "political"]},
    {"long_name": "Example Road", "types": ["route"]},
    {"long_name": "10", "types": ["street_number"]},
]}]}


def client():
    config = TelemetryConfig(cellular_location_provider="google", location_description_enabled=True,
                             cellular_location_proxy_url="http://127.0.0.1:7890")
    session = Mock()
    session.get.return_value = SimpleNamespace(status_code=200, json=lambda: PAYLOAD)
    clock = Mock(return_value=100)
    return GoogleLocationDescriptionResolver(config, session=session, clock=clock), session, clock


def test_city_falls_back_to_administrative_region_for_municipalities():
    result = google_place(PAYLOAD)
    assert (result["country"], result["country_code"], result["city"], result["district"]) == (
        "China", "CN", "Beijing", "Haidian")
    assert result["formatted_address"] == "China Beijing Haidian Example Road 10"
    assert result["road"] == "Example Road" and result["street_number"] == "10"


def test_description_is_cached_hourly_and_coordinate_changes_are_rate_limited():
    resolver, session, clock = client()
    first = resolver.resolve(POINT, lambda: "test-key")
    assert first["status"] == "valid"
    assert first["coordinate_key"] == "39.962,116.352"
    assert "test-key" not in str(first)
    assert session.get.call_args.kwargs["params"]["language"] == "zh-CN"
    assert session.get.call_args.kwargs["proxies"] == {"https": "http://127.0.0.1:7890"}
    assert session.get.call_args.kwargs["allow_redirects"] is False
    clock.return_value = 200
    assert resolver.resolve(POINT, lambda: "test-key") == first
    changed = {**POINT, "latitude": 40.2}
    assert resolver.resolve(changed, lambda: "test-key")["status"] == "pending"
    session.get.assert_called_once()
    clock.return_value = 700
    assert resolver.resolve(changed, lambda: "test-key")["status"] == "valid"
    assert session.get.call_count == 2
    clock.return_value = 3699
    resolver.resolve(POINT, lambda: "test-key")
    assert session.get.call_count == 2
    clock.return_value = 3700
    resolver.resolve(POINT, lambda: "test-key")
    assert session.get.call_count == 3


@pytest.mark.parametrize("point,key", [(None, "key"), ({**POINT, "latitude": float("nan")}, "key"), (POINT, "")])
def test_missing_coordinates_or_key_do_not_make_external_requests(point, key):
    resolver, session, _ = client()
    assert resolver.resolve(point, lambda: key)["status"] in {"unavailable", "credentials_required"}
    assert not session.mock_calls


def test_opencellid_credentials_are_never_sent_to_google_geocoding():
    resolver, session, _ = client()
    resolver.config.cellular_location_provider = "opencellid"
    reader = Mock()
    assert resolver.resolve(POINT, reader)["status"] == "disabled"
    reader.assert_not_called()
    assert not session.mock_calls


def test_network_errors_never_expose_credentials():
    resolver, session, _ = client()
    session.get.side_effect = requests.ConnectionError("https://maps.googleapis.com/?key=test-key")
    result = resolver.resolve(POINT, lambda: "test-key")
    assert result["status"] == "network_error"
    assert "test-key" not in str(result)


def test_detailed_addresses_keep_only_actual_nearby_units_returned_by_geocoding():
    resolver, session, _ = client()
    def unit(identity, latitude):
        return {"place_id": identity, "types": ["premise"], "formatted_address": "Example Road 10",
                "address_components": [{"long_name": identity, "types": ["premise"]}],
                "geometry": {"location": {"lat": latitude, "lng": POINT["longitude"]}}}
    near = unit("Example Institute", POINT["latitude"] + .001)
    far = unit("Distant Institute", POINT["latitude"] + .1)
    session.get.return_value = SimpleNamespace(status_code=200, json=lambda: {
        **PAYLOAD, "results": [*PAYLOAD["results"], near, far, near]})
    result = resolver.resolve(POINT, lambda: "test-key")
    assert result["formatted_address"] == PAYLOAD["results"][0]["formatted_address"]
    assert [item["name"] for item in result["units"]] == ["Example Institute"]
    assert 100 <= result["units"][0]["distance_m"] <= 120


def test_successful_address_survives_restart_without_another_geocoding_request():
    from .test_cellular_inertial import Store
    store = Store()
    first, session, clock = client()
    first.store = store
    result = first.resolve(POINT, lambda: "private-test-key")
    restored = GoogleLocationDescriptionResolver(first.config, session=Mock(), clock=clock, store=store)
    assert restored.resolve(POINT, lambda: "private-test-key") == result
    restored.session.get.assert_not_called()
    assert "private-test-key" not in str(store.values)
    first.session.get.side_effect = requests.ConnectionError('offline')
    clock.return_value = 4000
    stale = first.resolve(POINT, lambda: "private-test-key")
    assert stale["stale"] and stale["refresh_error"] == "network_error"
    assert stale["formatted_address"] == result["formatted_address"]
    assert stale["queried_at"] == result["queried_at"]


def test_tracker_only_attaches_place_names_to_the_corresponding_location():
    tracker = LocationTracker()
    tracker.set_description({"status": "valid", "coordinate_key": "39.962,116.352", "country": "China", "city": "Beijing"})
    robot = SimpleNamespace(current_map_id="201", current_map_version="v1")
    state = tracker.update({}, {"cellular_location": POINT}, robot, now=1000)
    assert state["description"]["city"] == "Beijing"
    state = tracker.update({}, {"cellular_location": {**POINT, "latitude": 40.2}}, robot, now=1000)
    assert state["description"] == {"status": "pending"}
    tracker.set_description({"status": "disabled"})
    assert tracker.update({}, {"cellular_location": POINT}, robot, now=1000)["description"]["status"] == "disabled"
