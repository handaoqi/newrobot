from copy import deepcopy
import json
import math
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from roamerx_edge.cellular_inertial import CellularInertialTracker, body_health_reason, healthy_body
from roamerx_edge.cellular_location import CellularLocationResolver
from roamerx_edge.config import TelemetryConfig
from roamerx_edge.geo_location import LocationTracker
from roamerx_edge.protocol import ProtocolError
from roamerx_edge.local_store import LocalStore


NOW = 1800000000.0
ROBOT = SimpleNamespace(current_map_id="201", current_map_version="v1")
CELL = {"radio": "NR5G-SA", "mcc": "460", "mnc": "01", "tac": "63011", "cell_id": "064C55103"}
POINT = {"source": "cellular", "provider": "google", "status": "valid", "coordinate_system": "WGS84",
         "latitude": 39.9616055, "longitude": 116.3520713, "accuracy_m": 104.499,
         "lookup_at": NOW, "sampled_at": NOW, "cell_identity": ["nr", 460, 1, 405521, 1690652931]}


class Store:
    def __init__(self): self.values = {}
    def get_metadata(self, key): return deepcopy(self.values.get(key))
    def set_metadata(self, key, value): self.values[key] = deepcopy(value)


def evidence(when=NOW, **changes):
    sample = {"x": 0.0, "y": 0.0, "yaw": 0.0, "xy_variance": .01, "yaw_variance": .001,
              "quaternion_norm": 1.0, "covariance_valid": True, "clock_valid": True,
              "received_at": when, "sampled_at": when, "publisher_id": "publisher-1",
              "generation": 1, "frame_id": "bmi088_odom", "sensor": "BMI088"}
    sample.update(changes)
    return {"sample": sample, "status": {"source": "bmi088_ins", "sensor": "BMI088", "body_heading_offset_rad": 0,
            "state": "ready", "generation": sample["generation"], "received_at": when},
            "stationary_seconds": 3}


def aligned(store=None):
    tracker = CellularInertialTracker(store)
    tracker.observe_anchor(POINT, evidence()["sample"])
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW):
        tracker.align_heading(0, evidence())
    return tracker


def test_manual_north_alignment_projects_relative_forward_motion_north():
    tracker = aligned()
    point, state = tracker.update(evidence(NOW + 2, x=10), {}, {}, ROBOT, NOW + 2)
    assert state["status"] == "ready"
    assert point["source"] == "cellular_imu" and point["estimated"] is True
    assert point["latitude"] > POINT["latitude"]
    assert point["longitude"] == pytest.approx(POINT["longitude"])
    assert point["relative_distance_m"] == 10
    assert point["accuracy_m"] is None
    assert point["anchor_accuracy_m"] == 104.499
    assert point["anchor_lookup_at"] == NOW


def test_diagnostics_explain_rejected_inertial_covariance_without_relaxing_quality_limits():
    ev = evidence(xy_variance=100)
    assert body_health_reason(ev['sample'], ev['status'], NOW) == 'position_uncertainty'
    _, state = aligned().update(ev, {}, {}, ROBOT, NOW)
    assert state['status'] == 'imu_unavailable'
    assert state['detail_reason'] == 'position_uncertainty'
    assert state['position_stddev_m'] == 10


def test_manual_east_alignment_and_turning_use_the_odom_frame():
    tracker = CellularInertialTracker()
    tracker.observe_anchor(POINT, evidence()["sample"])
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW): tracker.align_heading(90, evidence())
    point, _ = tracker.update(evidence(NOW + 2, x=10, yaw=math.pi / 2), {}, {}, ROBOT, NOW + 2)
    assert point["latitude"] == pytest.approx(POINT["latitude"])
    assert point["longitude"] > POINT["longitude"]


@pytest.mark.parametrize("change", [{"xy_variance": .65}, {"yaw_variance": .1}, {"publisher_id": ""},
                                    {"sampled_at": NOW - 1}, {"clock_valid": False}, {"quaternion_norm": 0},
                                    {"generation": None}, {"generation": True}])
def test_unhealthy_or_stale_imu_never_generates_live_coordinates(change):
    tracker = aligned()
    _, state = tracker.update(evidence(**change), {}, {}, ROBOT, NOW)
    assert state["status"] != "ready"


def test_source_reset_preserves_history_and_requires_a_new_paired_anchor():
    tracker = aligned()
    first, _ = tracker.update(evidence(), {}, {}, ROBOT, NOW)
    lost, state = tracker.update(evidence(NOW + 1, generation=2, x=0), {}, {}, ROBOT, NOW + 1)
    assert lost["status"] == "historical" and lost["latitude"] == first["latitude"]
    assert state["status"] == "anchor_unpaired"
    assert tracker.alignment is None


def test_same_epoch_survives_edge_restart_but_new_publisher_does_not():
    store = Store()
    tracker = aligned(store)
    tracker.update(evidence(), {}, {}, ROBOT, NOW)
    restored = CellularInertialTracker(store)
    point, state = restored.update(evidence(NOW + 1, x=2), {}, {}, ROBOT, NOW + 1)
    assert state["status"] == "ready" and point["relative_distance_m"] == 2
    _, state = restored.update(evidence(NOW + 2, publisher_id="publisher-2"), {}, {}, ROBOT, NOW + 2)
    assert state["status"] == "anchor_unpaired"


def test_automatic_map_alignment_requires_matching_map_version():
    tracker = CellularInertialTracker()
    tracker.observe_anchor(POINT, evidence()["sample"])
    reference = {"available": True, "map_id": "201", "map_version": "v1", "enu_to_map_yaw": .5}
    diagnostics = {"raw_pose": {"yaw": .5, "sampled_at": NOW, "localization_status": "normal"}}
    _, state = tracker.update(evidence(), diagnostics, {**reference, "map_version": "v2"}, ROBOT, NOW)
    assert state["status"] == "heading_unaligned"
    point, state = tracker.update(evidence(), diagnostics, reference, ROBOT, NOW)
    assert state["status"] == "ready" and point["alignment_source"] == "map"


@pytest.mark.parametrize("change", [{"x": 100}, {"sampled_at": NOW - 1}])
def test_same_epoch_discontinuity_latches_until_new_paired_anchor(change):
    store = Store()
    tracker = aligned(store)
    first, _ = tracker.update(evidence(), {}, {}, ROBOT, NOW)
    lost, state = tracker.update(evidence(NOW + .1, **change), {}, {}, ROBOT, NOW + .1)
    if "sampled_at" in change:
        # The clock jump must still pass freshness to be evaluated as a discontinuity.
        lost, state = tracker.update(evidence(NOW + .1, sampled_at=NOW - .05), {}, {}, ROBOT, NOW + .1)
    assert lost["status"] == "historical" and lost["latitude"] == first["latitude"]
    restored = CellularInertialTracker(store)
    _, state = restored.update(evidence(NOW + 1), {}, {}, ROBOT, NOW + 1)
    assert state["status"] == "anchor_unpaired"
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW + 1):
        with pytest.raises(ProtocolError): restored.align_heading(0, evidence(NOW + 1))
    restored.observe_anchor({**POINT, "lookup_at": NOW + 1}, evidence(NOW + 1)["sample"])
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW + 1):
        restored.align_heading(0, evidence(NOW + 1))
    assert restored.update(evidence(NOW + 1), {}, {}, ROBOT, NOW + 1)[1]["status"] == "ready"


def test_manual_alignment_rejects_motion_and_unpaired_anchors():
    tracker = CellularInertialTracker()
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW):
        with pytest.raises(ProtocolError, match="paired"): tracker.align_heading(90, evidence())
        tracker.observe_anchor(POINT, evidence()["sample"])
        with pytest.raises(ProtocolError, match="stationary"): tracker.align_heading(90, {**evidence(), "stationary_seconds": 0})
        for value in (True, None, float('nan'), -1, 360):
            with pytest.raises(ProtocolError): tracker.align_heading(value, evidence())


def test_bmi088_rejects_body_imu_and_does_not_guess_uncalibrated_mounting_heading():
    ev = evidence()
    assert not healthy_body({**ev["sample"], "frame_id": "body_imu_odom"}, ev["status"], NOW)
    assert not healthy_body(ev["sample"], {**ev["status"], "source": "body_imu_ins"}, NOW)
    tracker = CellularInertialTracker()
    tracker.observe_anchor(POINT, ev["sample"])
    ev["status"]["body_heading_offset_rad"] = None
    diagnostics = {"decision": {"rtk_heading_usable": True}, "raw_rtk": {"heading": {"heading_deg": 90, "sample_age_seconds": .1}}}
    assert tracker.update(ev, diagnostics, {}, ROBOT, NOW)[1]["status"] == "heading_unaligned"


def rtk_diagnostics():
    return {"decision": {"rtk_usable": True, "rtk_heading_usable": True},
            "raw_rtk": {"quality": "fixed", "received_at": NOW, "sample_age_seconds": .1,
                        "heading": {"heading_deg": 90, "usable": True,
                                    "measurement_stamp": NOW - .1, "sample_age_seconds": .1}}}


def test_fixed_rtk_aligns_and_reports_heading_without_overwriting_manual_alignment():
    tracker = CellularInertialTracker()
    tracker.observe_anchor(POINT, evidence()["sample"])
    _, state = tracker.update(evidence(), rtk_diagnostics(), {}, ROBOT, NOW)
    assert state["alignment_source"] == "rtk"
    assert state["aligned_heading_deg"] == pytest.approx(90)
    assert state["suggested_heading_deg"] == 90
    manual = aligned()
    _, state = manual.update(evidence(), rtk_diagnostics(), {}, ROBOT, NOW)
    assert state["alignment_source"] == "manual"
    assert state["aligned_heading_deg"] == 0


@pytest.mark.parametrize("change", ["float", "unusable_position", "unusable_heading", "stale_heading",
                                    "stale_position", "future_heading", "uncalibrated"])
def test_rtk_autofill_requires_fixed_fresh_position_heading_and_known_mounting(change):
    tracker = CellularInertialTracker()
    tracker.observe_anchor(POINT, evidence()["sample"])
    ev, diagnostics = evidence(), rtk_diagnostics()
    raw = diagnostics["raw_rtk"]
    if change == "float": raw["quality"] = "float"
    elif change == "unusable_position": diagnostics["decision"]["rtk_usable"] = False
    elif change == "unusable_heading": raw["heading"]["usable"] = False
    elif change == "stale_heading": raw["heading"]["measurement_stamp"] = NOW - 10
    elif change == "future_heading": raw["heading"]["measurement_stamp"] = NOW + 10
    elif change == "stale_position": raw["received_at"] = NOW - 10
    else: ev["status"]["body_heading_offset_rad"] = None
    _, state = tracker.update(ev, diagnostics, {}, ROBOT, NOW)
    assert state["alignment_source"] is None
    assert state["suggested_heading_deg"] is None


def test_manual_and_rtk_body_heading_apply_the_same_mounting_transform():
    ev = evidence()
    ev["status"].update(heading_reference="body", body_heading_offset_rad=math.pi / 2)
    manual, automatic = CellularInertialTracker(), CellularInertialTracker()
    for tracker in (manual, automatic): tracker.observe_anchor(POINT, ev["sample"])
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW):
        manual.align_heading(90, ev)
    automatic.update(ev, rtk_diagnostics(), {}, ROBOT, NOW)
    assert manual.alignment["rotation"] == pytest.approx(automatic.alignment["rotation"])


def test_reset_uses_raw_stationarity_even_when_estimated_covariance_exceeds_limits():
    tracker = aligned()
    ev = evidence(xy_variance=100, yaw_variance=100)
    ev["status"]["stationary"] = True
    _, state = tracker.update(ev, {}, {}, ROBOT, NOW)
    assert state["can_align"] is False
    assert state["can_reset"] is True
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW):
        tracker.require_reset_stationary(ev)
        ev["status"]["stationary"] = False
        with pytest.raises(ProtocolError, match="not_stationary"):
            tracker.require_reset_stationary(ev)
        ev["status"].update(stationary=True, received_at=NOW - 2)
        with pytest.raises(ProtocolError, match="stale_status"):
            tracker.require_reset_stationary(ev)


def test_explicit_reset_invalidates_origin_pairing_and_alignment_and_preserves_history():
    store = Store()
    tracker = aligned(store)
    point, _ = tracker.update(evidence(), {}, {}, ROBOT, NOW)
    tracker.invalidate_after_reset()
    tracker = CellularInertialTracker(store)
    tracker.observe_anchor(POINT, evidence(NOW + 1, generation=2)["sample"])
    after, state = tracker.update(evidence(NOW + 1, generation=2), {}, {}, ROBOT, NOW + 1)
    assert after["status"] == "historical" and after["latitude"] == point["latitude"]
    assert state["status"] == "anchor_unpaired" and state["alignment_source"] is None


def test_failed_inertial_estimate_does_not_jump_back_to_old_cell_centroid():
    tracker = LocationTracker()
    estimated = {**POINT, "source": "cellular_imu", "estimated": True, "anchor_lookup_at": NOW}
    tracker.update({}, {"cellular_imu": estimated, "cellular_location": POINT}, ROBOT, NOW)
    state = tracker.update({}, {"cellular_imu": {"status": "imu_unavailable"},
                               "cellular_location": {**POINT, "sampled_at": NOW + 5}}, ROBOT, NOW + 5)
    assert state["selected"]["source"] == "cellular_imu" and state["selected"]["status"] == "historical"
    state = tracker.update({}, {"cellular_location": {**POINT, "sampled_at": NOW + 6, "lookup_at": NOW + 6}}, ROBOT, NOW + 6)
    assert state["selected"]["source"] == "cellular"


def make_resolver(monkeypatch, store=None):
    monkeypatch.setenv("TEST_GEO_KEY", "test-private-key")
    session = Mock()
    session.post.return_value = SimpleNamespace(status_code=200, json=lambda: {"location": {"lat": 39.9, "lng": 116.3}, "accuracy": 100})
    clock = Mock(return_value=100)
    config = TelemetryConfig(cellular_location_provider="google", cellular_location_api_key_env="TEST_GEO_KEY", cellular_location_api_key_file="")
    return CellularLocationResolver(config, session=session, clock=clock, store=store), session, clock


def network(when, cell=None): return {"sampled_at": when, "cells": [cell or CELL]}


def test_restart_keeps_daily_timer_and_credential_never_enters_persisted_cache(monkeypatch):
    store = Store()
    first, session, _ = make_resolver(monkeypatch, store)
    first.resolve(network(NOW), NOW)
    restored, session2, clock = make_resolver(monkeypatch, store)
    clock.return_value = 0
    result = restored.resolve(network(NOW + 3600), NOW + 3600)
    assert result["cached"] and result["lookup_at"] == NOW
    session2.post.assert_not_called()
    assert 'test-private-key' not in str(store.values)
    clock.return_value = 90000
    assert restored.resolve(network(NOW + 86400), NOW + 86400)["cached"] is False


def test_upgrade_preserves_previous_real_lookup_time_without_an_extra_request(monkeypatch, tmp_path):
    (tmp_path / "geo-location.json").write_text(json.dumps({"sources": {"cellular": POINT},
        "cells": [CELL], "cells_sampled_at": NOW}))
    store = LocalStore(str(tmp_path / "edge.db"))
    try:
        with patch("roamerx_edge.cellular_location.time.time", return_value=NOW + 10):
            client, session, _ = make_resolver(monkeypatch, store)
        result = client.resolve(network(NOW + 10), NOW + 10)
        assert result["cached"] and result["lookup_at"] == NOW
        assert result["refresh_policy"] == "same_cell_daily"
        session.post.assert_not_called()
    finally:
        store.close()


def test_repeated_handover_does_not_push_deadline_or_reuse_old_cell_cache(monkeypatch):
    client, session, clock = make_resolver(monkeypatch)
    client.resolve(network(NOW), NOW)
    for offset, cellid in ((10, "064C55104"), (300, "064C55105"), (599, "064C55103")):
        clock.return_value = 100 + offset
        result = client.resolve(network(NOW + offset, {**CELL, "cell_id": cellid}), NOW + offset)
        assert result["status"] == "rate_limited"
        assert result["pending_since"] == NOW + 10
        assert result["next_lookup_at"] <= NOW + 610
    clock.return_value = 700
    assert client.resolve(network(NOW + 600), NOW + 600)["cached"] is False
    assert session.post.call_count == 2


def test_manual_refresh_bypasses_daily_cache_but_not_global_cooldown(monkeypatch):
    client, session, clock = make_resolver(monkeypatch)
    client.resolve(network(NOW), NOW)
    clock.return_value = 101
    assert client.resolve(network(NOW + 1), NOW + 1, force=True)["status"] == "rate_limited"
    clock.return_value = 700
    result = client.resolve(network(NOW + 600), NOW + 600, force=True)
    assert result["status"] == "valid" and result["refresh_policy"] == "manual"
    assert session.post.call_count == 2
