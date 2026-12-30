import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from roamerx_edge.command_processor import CommandProcessor
from roamerx_edge.config import SafetyConfig, TelemetryConfig
from roamerx_edge.local_store import LocalStore
from roamerx_edge.modem_location import ModemLocationProbe
from roamerx_edge.protocol import ProtocolError
from roamerx_edge.ros_adapter import RosAdapter
from roamerx_edge.safety_policy import RuntimeSafetyState, SafetyPolicy
from roamerx_edge.telemetry_collector import TelemetryCollector

from .test_cellular_inertial import NOW, POINT, ROBOT, evidence


@pytest.mark.parametrize("action,payload", [("align_heading", {"heading_deg": 90}), ("reanchor", {}), ("reset_imu", {})])
def test_geographic_command_dispatch_is_idempotent_and_never_calls_navigation(tmp_path, action, payload):
    raw = json.loads((Path(__file__).parent / "fixtures/task_start.json").read_text())
    raw["message_type"] = "geo_location." + action
    now = datetime.now(timezone.utc)
    raw["payload"].update(command=payload, issued_at=now.isoformat(), expires_at=(now + timedelta(seconds=120)).isoformat())
    adapter, executor = Mock(), Mock()
    executor.context = None
    getattr(adapter, action).return_value = {"status": "completed"}
    store = LocalStore(str(tmp_path / "edge.db"))
    try:
        processor = CommandProcessor(robot_id="rx-001", store=store,
            safety=SafetyPolicy(SafetyConfig(), RuntimeSafetyState()), task_executor=executor,
            geographic_adapter=adapter, publish_ack=Mock(), publish_result=Mock())
        ack, result = processor.handle_command(raw)
        assert ack["payload"]["ack"] == "accepted"
        assert result["payload"]["status"] == "succeeded"
        processor.handle_command(raw)
        getattr(adapter, action).assert_called_once_with(payload)
        assert executor.mock_calls == []
    finally:
        store.close()


@pytest.mark.parametrize("paired", [True, False])
def test_reanchor_reports_success_only_after_healthy_sample_pairing(paired):
    telemetry = Mock()
    telemetry.body_inertial_evidence.return_value = evidence()
    telemetry.body_inertial_at.return_value = evidence()["sample"] if paired else None
    probe = ModemLocationProbe(TelemetryConfig(cellular_inertial_enabled=True), telemetry)
    probe.resolver = Mock()
    probe.resolver.resolve.return_value = dict(POINT)
    probe.resolver.observe.return_value = None
    probe.poll_inertial = Mock()
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW):
        if paired:
            assert probe.reanchor({})["status"] == "completed"
        else:
            with pytest.raises(ProtocolError, match="paired"):
                probe.reanchor({})
    probe.resolver.resolve.assert_called_once_with(telemetry.latest_network.return_value, force=True)


def test_humble_odometry_callback_uses_cached_unambiguous_endpoint_identity():
    adapter = object.__new__(RosAdapter)
    adapter.telemetry = Mock()
    adapter._geographic_body_topic = "/odom/bmi088_ins"
    adapter._geographic_body_gid = ""
    adapter._geographic_body_gid_checked_at = 0
    adapter.get_publishers_info_by_topic = Mock(return_value=[SimpleNamespace(endpoint_gid=[1, 2, 3])])
    with patch("roamerx_edge.ros_adapter.time.monotonic", return_value=10):
        adapter._on_geographic_body_odometry("sample")
        adapter._on_geographic_body_odometry("sample")
    adapter.get_publishers_info_by_topic.assert_called_once()
    adapter.telemetry.on_body_inertial_odometry.assert_called_with("sample", "010203")
    adapter.get_publishers_info_by_topic.return_value.append(SimpleNamespace(endpoint_gid=[4, 5, 6]))
    with patch("roamerx_edge.ros_adapter.time.monotonic", return_value=12):
        adapter._on_geographic_body_odometry("sample")
    adapter.telemetry.on_body_inertial_odometry.assert_called_with("sample", "")


def test_reset_waits_for_a_new_healthy_generation_and_does_not_query_google():
    before, after = evidence(xy_variance=100), evidence(generation=2)
    before["status"]["stationary"] = True
    telemetry, reset, resolver = Mock(), Mock(), Mock()
    telemetry.body_inertial_evidence.side_effect = [before, before, after]
    probe = ModemLocationProbe(TelemetryConfig(cellular_inertial_enabled=True), telemetry,
                              resolver=resolver, reset_imu=reset)
    probe.inertial.observe_anchor(POINT, before["sample"])
    probe.poll_inertial = Mock()
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW), patch("roamerx_edge.modem_location.time.sleep"):
        result = probe.reset_imu({})
    assert result["generation"] == 2 and result["requires_reanchor"] is True
    assert probe.inertial.anchor["sample"] is None
    reset.assert_called_once_with()
    resolver.resolve.assert_not_called()


def test_rejected_reset_keeps_anchor_and_does_not_call_filter():
    telemetry, reset = Mock(), Mock()
    telemetry.body_inertial_evidence.return_value = evidence()
    probe = ModemLocationProbe(TelemetryConfig(cellular_inertial_enabled=True), telemetry, reset_imu=reset)
    probe.inertial.observe_anchor(POINT, evidence()["sample"])
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW):
        with pytest.raises(ProtocolError, match="not_stationary"):
            probe.reset_imu({})
    reset.assert_not_called()
    assert probe.inertial.anchor["sample"] is not None


def test_reset_timeout_does_not_report_calibration_success():
    ev = evidence()
    ev["status"]["stationary"] = True
    telemetry = Mock()
    telemetry.body_inertial_evidence.return_value = ev
    probe = ModemLocationProbe(TelemetryConfig(cellular_inertial_enabled=True), telemetry, reset_imu=Mock())
    probe.poll_inertial = Mock()
    with patch("roamerx_edge.cellular_inertial.time.time", return_value=NOW), \
            patch("roamerx_edge.modem_location.time.monotonic", side_effect=[0, 21]):
        with pytest.raises(ProtocolError, match="did not finish"):
            probe.reset_imu({})


def odometry(when=NOW):
    pose = SimpleNamespace(position=SimpleNamespace(x=0, y=0), orientation=SimpleNamespace(x=0, y=0, z=0, w=1))
    velocity = SimpleNamespace(linear=SimpleNamespace(x=0, y=0, z=0), angular=SimpleNamespace(x=0, y=0, z=0))
    covariance = [0.0] * 36
    covariance[0] = covariance[7] = .01
    covariance[35] = .001
    return SimpleNamespace(header=SimpleNamespace(stamp=SimpleNamespace(sec=int(when), nanosec=int((when % 1)*1e9)), frame_id="bmi088_odom"),
        pose=SimpleNamespace(pose=pose, covariance=covariance), twist=SimpleNamespace(twist=velocity))


def test_telemetry_pairs_only_healthy_samples_and_resets_stationary_evidence():
    collector = TelemetryCollector(ROBOT, RuntimeSafetyState())
    with patch("roamerx_edge.telemetry_collector.time.time", return_value=NOW):
        collector.on_body_inertial_status({"source": "bmi088_ins", "sensor": "BMI088", "state": "ready", "generation": 1, "clock_offset_seconds": 0})
        collector.on_body_inertial_odometry(odometry(), "publisher-1")
        assert collector.body_inertial_at(NOW)["publisher_id"] == "publisher-1"
        assert collector.body_inertial_at(NOW - 1) is None
    for step in range(1, 12):
        when = NOW + step / 10
        with patch("roamerx_edge.telemetry_collector.time.time", return_value=when):
            collector.on_body_inertial_odometry(odometry(when), "publisher-1")
    with patch("roamerx_edge.telemetry_collector.time.time", return_value=NOW + 1.1):
        assert collector.body_inertial_evidence()["stationary_seconds"] >= 1
        collector.on_body_inertial_status({"state": "calibrating", "generation": 2})
        assert collector.body_inertial_evidence()["stationary_seconds"] == 0
