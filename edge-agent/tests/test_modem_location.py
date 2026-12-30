from datetime import datetime, timezone
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pynmea2
import pytest
import requests

from roamerx_edge.cellular_location import CellularLocationResolver, cell_identity, google_request
from roamerx_edge.config import TelemetryConfig
from roamerx_edge.modem_location import ModemLocationProbe, native_position
from roamerx_edge.safety_policy import RuntimeSafetyState
from roamerx_edge.telemetry_collector import TelemetryCollector


NOW = datetime(2026, 12, 28, 15, 0, 0, tzinfo=timezone.utc).timestamp()
CELL = {"radio": "NR5G-SA", "mcc": "460", "mnc": "01", "cell_id": "064C55103", "tac": "63011"}


def response(payload=None, status=200):
    return SimpleNamespace(status_code=status, json=lambda: payload)


def network(sampled_at=NOW, cell=None):
    return {"sampled_at": sampled_at, "cells": [cell or CELL]}


def resolver(monkeypatch, provider="opencellid", **changes):
    monkeypatch.setenv("ROAMERX_TEST_LOCATION_KEY", "private-test-value")
    config = TelemetryConfig(cellular_location_provider=provider,
                             cellular_location_api_key_env="ROAMERX_TEST_LOCATION_KEY",
                             cellular_location_api_key_file="", **changes)
    session = Mock()
    session.get.return_value = response({"lat": 31.2, "lon": 121.4, "range": 1500})
    session.post.return_value = response({"location": {"lat": 31.2, "lng": 121.4}, "accuracy": 1500})
    return CellularLocationResolver(config, session=session, clock=lambda: 100), session


def nmea(when=NOW, status="A"):
    value = datetime.fromtimestamp(when, timezone.utc)
    return str(pynmea2.RMC("GP", "RMC", [value.strftime("%H%M%S"), status, "3112.000", "N",
                                        "12124.000", "E", "0", "0", value.strftime("%d%m%y"), "", ""]))


def test_nr_identity_preserves_all_36_bits_and_is_not_sent_as_lte():
    identity = cell_identity({**CELL, "cell_id": "FFFFFFFFF"})
    assert identity == ("nr", 460, 1, int("63011", 16), 68719476735)
    payload = google_request(identity)
    assert payload["radioType"] == "nr"
    assert payload["considerIp"] is False
    assert payload["cellTowers"][0]["newRadioCellId"] == 68719476735
    assert "cellId" not in payload["cellTowers"][0]


@pytest.mark.parametrize("changes", [{"radio": "NR5G-NSA"}, {"cell_id": "1000000000"},
                                    {"tac": "1000000"}, {"mnc": "oops"}])
def test_unusable_cell_identity_is_rejected(changes):
    with pytest.raises((ValueError, KeyError)):
        cell_identity({**CELL, **changes})


@pytest.mark.parametrize("provider", ["opencellid", "google"])
def test_provider_uses_explicit_radio_and_returns_coarse_wgs84(monkeypatch, provider):
    client, session = resolver(monkeypatch, provider)
    point = client.resolve(network(), NOW)
    assert point["status"] == "valid"
    assert point["source"] == "cellular"
    assert point["coordinate_system"] == "WGS84"
    assert point["accuracy_m"] == 1500
    assert point["sampled_at"] == NOW
    assert "private-test-value" not in str(point)
    call = session.post.call_args if provider == "google" else session.get.call_args
    assert call.kwargs["timeout"] == 3
    assert call.kwargs["allow_redirects"] is False
    assert "proxies" not in call.kwargs
    if provider == "google":
        assert call.kwargs["json"]["considerIp"] is False
    else:
        assert call.kwargs["params"]["radio"] == "NR"
        assert call.kwargs["params"]["cellid"] == int(CELL["cell_id"], 16)


@pytest.mark.parametrize("provider", ["opencellid", "google"])
def test_location_proxy_is_explicit_and_does_not_change_process_environment(monkeypatch, provider):
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9999")
    proxy = "http://127.0.0.1:7890"
    client, session = resolver(monkeypatch, provider, cellular_location_proxy_url=proxy)
    result = client.resolve(network(), NOW)
    assert result["status"] == "valid"
    call = session.post.call_args if provider == "google" else session.get.call_args
    assert call.kwargs["proxies"] == {"https": proxy}
    assert call.kwargs["allow_redirects"] is False
    assert os.environ["https_proxy"] == "http://127.0.0.1:9999"
    assert proxy not in str(result)


def test_missing_key_never_contacts_provider(monkeypatch):
    client, session = resolver(monkeypatch)
    monkeypatch.delenv("ROAMERX_TEST_LOCATION_KEY")
    assert client.resolve(network(), NOW)["status"] == "credentials_required"
    assert not session.mock_calls


def test_success_cache_uses_current_cell_observation_and_never_refreshes_stale_data(monkeypatch):
    client, session = resolver(monkeypatch)
    assert not client.resolve(network(), NOW)["cached"]
    cached = client.resolve(network(NOW + 10), NOW + 10)
    assert cached["cached"] is True
    assert cached["sampled_at"] == NOW + 10
    assert client.resolve(network(NOW + 10), NOW + 41)["status"] == "stale_cell_data"
    session.get.assert_called_once()


def test_new_cell_waits_for_rate_limit_instead_of_reusing_previous_cell_position(monkeypatch):
    client, session = resolver(monkeypatch)
    client.resolve(network(), NOW)
    result = client.resolve(network(cell={**CELL, "cell_id": "064C55104"}), NOW)
    assert result["status"] == "rate_limited"
    assert "latitude" not in result
    session.get.assert_called_once()


@pytest.mark.parametrize("code,status", [(401, "authentication_required"), (403, "authentication_required"),
                                       (404, "cell_not_found"), (429, "quota_exceeded"), (302, "lookup_failed")])
def test_http_failures_are_explicit_and_have_no_coordinates(monkeypatch, code, status):
    client, session = resolver(monkeypatch)
    session.get.return_value = response(status=code)
    point = client.resolve(network(), NOW)
    assert point["status"] == status
    assert "latitude" not in point


def test_actual_opencellid_key_error_is_not_a_location(monkeypatch):
    client, session = resolver(monkeypatch)
    session.get.return_value = response({"error": "API Key not known", "code": 2})
    assert client.resolve(network(), NOW)["status"] == "authentication_required"


@pytest.mark.parametrize("payload,status", [
    ({"error": "Cell not found", "code": 1}, "cell_not_found"),
    ({"error": "Daily limit exceeded for your API key", "code": 7}, "quota_exceeded"),
])
def test_opencellid_json_errors_distinguish_coverage_and_quota(monkeypatch, payload, status):
    client, session = resolver(monkeypatch)
    session.get.return_value = response(payload)
    assert client.resolve(network(), NOW)["status"] == status


@pytest.mark.parametrize("payload,ttl", [
    ({"error": "Cell not found", "code": 1}, 86400),
    ({"error": "Daily limit exceeded for your API key", "code": 7}, 86400),
    ({"error": "API Key not known", "code": 2}, 86400),
    ({}, 600),
])
def test_failed_lookups_back_off_and_retry_after_expiry(monkeypatch, payload, ttl):
    client, session = resolver(monkeypatch)
    clock = Mock(return_value=100)
    client.clock = clock
    session.get.return_value = response(payload)
    first = client.resolve(network(), NOW)
    clock.return_value = 100 + ttl - 1
    cached = client.resolve(network(NOW + ttl - 1), NOW + ttl - 1)
    assert cached["cached"] is True
    assert cached["status"] == first["status"]
    assert cached["sampled_at"] == NOW + ttl - 1
    session.get.assert_called_once()
    clock.return_value = 100 + ttl
    session.get.return_value = response({"lat": 31.2, "lon": 121.4, "range": 1500})
    assert client.resolve(network(NOW + ttl), NOW + ttl)["status"] == "valid"
    assert session.get.call_count == 2


def test_replacing_key_file_invalidates_authentication_cache_and_preserves_rate_limit(monkeypatch, tmp_path):
    client, session = resolver(monkeypatch)
    monkeypatch.delenv("ROAMERX_TEST_LOCATION_KEY")
    path = tmp_path / "location.key"
    path.write_text("old-test-key\n")
    client.config.cellular_location_api_key_file = str(path)
    clock = Mock(return_value=100)
    client.clock = clock
    session.get.return_value = response({"error": "API Key not known", "code": 2})
    assert client.resolve(network(), NOW)["status"] == "authentication_required"
    path.write_text("new-test-key\n")
    clock.return_value = 101
    assert client.resolve(network(NOW + 1), NOW + 1)["status"] == "rate_limited"
    session.get.assert_called_once()
    clock.return_value = 700
    session.get.return_value = response({"lat": 31.2, "lon": 121.4, "range": 1500})
    result = client.resolve(network(NOW + 600), NOW + 600)
    assert result["status"] == "valid"
    assert result["cached"] is False
    assert session.get.call_count == 2
    assert session.get.call_args.kwargs["params"]["key"] == "new-test-key"
    assert "test-key" not in str(result)


def motion(when, x=0, speed=0, version="v1"):
    return {"x": x, "y": 0, "speed_mps": speed, "sampled_at": when,
            "localization_status": "normal", "frame_id": "map", "map_id": "201", "map_version": version}


def test_same_cell_refreshes_daily_and_keeps_actual_lookup_time(monkeypatch):
    client, session = resolver(monkeypatch)
    clock = Mock(return_value=100)
    client.clock = clock
    first = client.resolve(network(), NOW, motion=motion(NOW))
    assert first["refresh_interval_seconds"] == 86400
    for offset in (300, 600, 3600, 86399):
        clock.return_value = 100 + offset
        result = client.resolve(network(NOW + offset), NOW + offset, motion=motion(NOW + offset))
        assert result["cached"] is True
        assert result["lookup_at"] == NOW
        assert result["sampled_at"] == NOW + offset
    session.get.assert_called_once()
    clock.return_value = 86500
    assert client.resolve(network(NOW + 86400), NOW + 86400)["cached"] is False
    assert session.get.call_count == 2


def test_motion_does_not_trigger_additional_google_requests_in_same_cell(monkeypatch):
    client, session = resolver(monkeypatch)
    clock = Mock(return_value=100)
    client.clock = clock
    client.resolve(network(), NOW, motion=motion(NOW))
    for offset in (10, 599):
        clock.return_value = 100 + offset
        result = client.resolve(network(NOW + offset), NOW + offset, motion=motion(NOW + offset, x=2))
        assert result["refresh_policy"] == "same_cell_daily"
        assert result["refresh_interval_seconds"] == 86400
        assert result["cached"] is True
    session.get.assert_called_once()
    clock.return_value = 700
    result = client.resolve(network(NOW + 600), NOW + 600, motion=motion(NOW + 600, x=2))
    assert result["cached"] is True
    assert session.get.call_count == 1
    clock.return_value = 1300
    result = client.resolve(network(NOW + 1200), NOW + 1200, motion=motion(NOW + 1200, x=2))
    assert result["refresh_policy"] == "same_cell_daily"
    assert result["cached"] is True
    assert session.get.call_count == 1


def test_serving_cell_changes_obey_global_ten_minute_limit_without_wrong_coordinates(monkeypatch):
    client, session = resolver(monkeypatch)
    clock = Mock(return_value=100)
    client.clock = clock
    client.resolve(network(), NOW)
    changed = {**CELL, "cell_id": "064C55104"}
    for offset in (10, 599):
        clock.return_value = 100 + offset
        result = client.resolve(network(NOW + offset, changed), NOW + offset)
        assert result["status"] == "rate_limited"
        assert "latitude" not in result
    session.get.assert_called_once()
    clock.return_value = 700
    result = client.resolve(network(NOW + 600, changed), NOW + 600)
    assert result["status"] == "valid"
    assert session.get.call_count == 2


def test_gap_and_motion_do_not_reset_daily_schedule(monkeypatch):
    client, session = resolver(monkeypatch)
    clock = Mock(return_value=100)
    client.clock = clock
    client.resolve(network(), NOW, motion=motion(NOW))
    clock.return_value = 110
    client.resolve(network(NOW + 10), NOW + 10, motion=motion(NOW + 10, x=2))
    clock.return_value = 1300
    result = client.resolve(network(NOW + 1200), NOW + 1200, motion=motion(NOW + 1200, x=2))
    assert result["cached"] is True
    assert session.get.call_count == 1


@pytest.mark.parametrize("pose", [motion(NOW - 10, x=100, speed=1), motion(NOW + 600, x=100, version="v2")])
def test_stale_motion_and_map_frame_changes_do_not_trigger_moving_refresh(monkeypatch, pose):
    client, session = resolver(monkeypatch)
    clock = Mock(return_value=100)
    client.clock = clock
    client.resolve(network(), NOW, motion=motion(NOW))
    clock.return_value = 700
    result = client.resolve(network(NOW + 600), NOW + 600, motion=pose)
    assert result["refresh_policy"] == "same_cell_daily"
    session.get.assert_called_once()


def test_speed_without_cell_change_never_triggers_google_refresh(monkeypatch):
    client, session = resolver(monkeypatch)
    clock = Mock(return_value=100)
    client.clock = clock
    client.resolve(network(), NOW)
    clock.return_value = 700
    result = client.resolve(network(NOW + 600), NOW + 600,
                            motion={"sampled_at": NOW + 600, "speed_mps": -0.2})
    assert result["refresh_policy"] == "same_cell_daily"
    assert result["cached"] is True
    assert session.get.call_count == 1


def test_non_json_provider_response_is_not_reported_as_a_network_failure(monkeypatch):
    client, session = resolver(monkeypatch)
    reply = Mock(status_code=200)
    reply.json.side_effect = requests.exceptions.JSONDecodeError("invalid JSON", "<html>", 0)
    session.get.return_value = reply
    assert client.resolve(network(), NOW)["status"] == "invalid_response"


def test_network_exception_does_not_expose_key(monkeypatch):
    client, session = resolver(monkeypatch)
    session.get.side_effect = requests.ConnectionError("https://opencellid.org/?key=private-test-value")
    point = client.resolve(network(), NOW)
    assert point["status"] == "network_error"
    assert "private-test-value" not in str(point)


@pytest.mark.parametrize("payload", [{}, {"lat": float("nan"), "lon": 121}, {"lat": 91, "lon": 121},
                                    {"lat": True, "lon": 121}])
def test_invalid_provider_coordinates_never_become_a_fix(monkeypatch, payload):
    client, session = resolver(monkeypatch)
    session.get.return_value = response(payload)
    assert client.resolve(network(), NOW)["status"] == "invalid_response"


def test_checked_rmc_measurement_keeps_its_actual_timestamp():
    point = native_position({"complete": True, "ok": True, "response": nmea(NOW - 1)}, NOW)
    assert point["status"] == "valid"
    assert point["source"] == "module_gnss"
    assert point["sampled_at"] == NOW - 1
    assert point["latitude"] == pytest.approx(31.2)
    assert point["accuracy_m"] is None


@pytest.mark.parametrize("raw", [nmea(NOW - 20), nmea(status="V"), nmea()[:-2] + "00",
                                "$MYGPSPOS: 31.2,121.4\r\nOK\r\n", "\r\nOK\r\n"])
def test_native_ok_or_unverified_format_is_not_a_fix(raw):
    point = native_position({"complete": True, "ok": True, "response": raw}, NOW)
    assert point["status"] in {"no_coordinates", "no_fix"}
    assert "latitude" not in point


def test_network_refresh_does_not_erase_independent_location_sources():
    collector = TelemetryCollector(SimpleNamespace(current_map_id="201", current_map_version="v1"), RuntimeSafetyState())
    collector.on_location_sources(module_gnss={"status": "no_coordinates"},
                                  cellular_location={"status": "credentials_required", "provider": "opencellid"})
    collector.on_network("5G SA", 50, cells=[CELL], module_capabilities={"model": "RG255AA-CN"})
    status = collector.build_status_snapshot()
    assert status["network"]["module_gnss"]["status"] == "no_coordinates"
    geo = collector.update_geo_location()
    assert geo["sources"]["cellular"]["status"] == "credentials_required"
    assert geo["module"]["model"] == "RG255AA-CN"


def test_live_modem_empty_ok_is_reported_without_claiming_gnss_support():
    telemetry = Mock()
    replies = [{"command": "AT$MYGPSPOS?", "response": "\r\nOK\r\n", "ok": True, "complete": True}]
    query = Mock(return_value=replies)
    probe = ModemLocationProbe(TelemetryConfig(modem_location_enabled=True), telemetry, query=query, resolver=Mock())
    probe.poll_native()
    result = telemetry.on_location_sources.call_args.kwargs
    assert result["module_gnss"]["status"] == "no_coordinates"
    assert result["module_capabilities"]["gnss"] == "not_verified"
    assert result["module_query"]["responding"] is True
    probe.poll_native()
    assert query.call_args.args[1] == ["AT$MYGPSPOS?"]


def test_busy_native_port_does_not_refresh_or_erase_a_previous_fix():
    telemetry = TelemetryCollector(SimpleNamespace(current_map_id="201", current_map_version="v1"), RuntimeSafetyState())
    query = Mock(side_effect=BlockingIOError("busy"))
    probe = ModemLocationProbe(TelemetryConfig(modem_location_enabled=True), telemetry, query=query, resolver=Mock())
    probe.poll_native()
    assert telemetry.latest_network()["module_gnss"]["status"] == "port_busy"
    point = {"latitude": 31.2, "longitude": 121.4, "sampled_at": NOW, "status": "valid"}
    telemetry.on_location_sources(module_gnss=point)
    probe.poll_native()
    assert telemetry.latest_network()["module_gnss"] == point
