from types import SimpleNamespace
import time
import threading

import pytest

from roamerx_edge.navigation_source import body_inertial_source_ready
from roamerx_edge.ros_adapter import RosAdapter
from roamerx_edge.task_executor import TaskExecutor


def decision():
    return {'active_source': 'body_imu_ins', 'continuous_source': 'body_imu_ins',
            'body_imu_healthy': True, 'body_imu_map_aligned': True,
            'body_imu_sample_age_seconds': 0.01, 'sample_age_seconds': 0.01,
            'body_imu_reported_at_unix': time.time(),
            'absolute_stable': False}


@pytest.mark.parametrize('patch', [
    {'body_imu_healthy': False}, {'body_imu_map_aligned': False},
    {'body_imu_sample_age_seconds': 0.3}, {'body_imu_sample_age_seconds': float('nan')},
    {'sample_age_seconds': 1.0}, {'active_source': 'lio_imu'},
    {'body_imu_reported_at_unix': 1.0},
])
def test_inertial_source_requires_explicit_selection_alignment_and_fresh_data(patch):
    assert body_inertial_source_ready({**decision(), **patch}) is False


def test_missing_source_age_is_rejected():
    source = decision()
    del source['body_imu_sample_age_seconds']
    assert body_inertial_source_ready(source) is False


def test_inertial_source_is_ready_without_becoming_an_absolute_seed():
    adapter = object.__new__(RosAdapter)
    adapter.telemetry = SimpleNamespace(localization_decision=decision)
    adapter._trusted_pose_frozen = True
    adapter._last_trusted_pose = {'x': 12.0, 'y': -4.0}
    assert adapter._fast_lio_handoff_ready() is True
    assert adapter._absolute_localization_stable() is False
    adapter.accept_startup_trusted_pose()
    assert adapter._last_trusted_pose == {'x': 12.0, 'y': -4.0}


def test_waypoint_gate_uses_selected_inertial_health_instead_of_lio_health():
    executor = object.__new__(TaskExecutor)
    executor.navigation = SimpleNamespace(localization_decision=decision)
    executor._outdoor_navigation_profile = lambda: False
    assert executor._absolute_localization_ready(timeout_seconds=0.1) is True
    executor.navigation.localization_decision = lambda: {**decision(), 'body_imu_healthy': False}
    assert executor._absolute_localization_ready(timeout_seconds=0.1) is False


def test_final_gate_accepts_healthy_explicit_body_source_with_fresh_normal_samples():
    adapter = object.__new__(RosAdapter)
    adapter.telemetry = SimpleNamespace(localization_decision=decision)
    adapter._localization_sample_condition = threading.Condition()
    adapter._localization_status_sample_times = [(i, 3, time.monotonic()) for i in range(3)]
    adapter.lio_readiness = lambda **kwargs: {'ready': False}
    result = adapter.wait_for_final_localization_gate(timeout_seconds=0.01)
    assert result['accepted'] is True
    assert result['body_imu_ready'] is True
    assert result['fast_lio']['ready'] is False


def test_shadow_ndt_failure_does_not_replace_selected_inertial_failure_detection():
    adapter = object.__new__(RosAdapter)
    adapter.telemetry = SimpleNamespace(
        localization_decision=decision, on_scan_matching_status=lambda *args, **kwargs: None)
    adapter.safety_config = SimpleNamespace(ndt_failure_score=0.4)
    adapter._ndt_failure_count = 2
    adapter._ndt_failure_notified = False
    adapter._record_scan_matching_performance = lambda started: None
    adapter._on_scan_matching_status(
        SimpleNamespace(has_converged=False, matching_error=1.0, inlier_fraction=0.0))
    assert adapter._ndt_failure_count == 0
