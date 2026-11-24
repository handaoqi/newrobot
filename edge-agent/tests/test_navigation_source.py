from types import SimpleNamespace
import time
import threading

import pytest

from roamerx_edge.navigation_source import automatic_source_ready, body_inertial_source_ready
from roamerx_edge.ros_adapter import RosAdapter
from roamerx_edge.task_executor import TaskExecutor
from roamerx_edge.local_store import LocalStore


def decision():
    return {'active_source': 'body_imu_ins', 'continuous_source': 'body_imu_ins',
            'body_imu_healthy': True, 'body_imu_map_aligned': True,
            'body_imu_sample_age_seconds': 0.01, 'sample_age_seconds': 0.01,
            'body_imu_reported_at_unix': time.time(),
            'absolute_stable': False}


def automatic_decision():
    return dict(active_source='body_fused', navigation_strategy='imu_waypoint_auto', ready=True,
                reported_at_unix=time.time(), sample_age_seconds=.01, anchor_age_seconds=.1,
                absolute_stable=True, arrival_ready=True, position_ready=True, position_within_bound=True,
                task_id='t1', waypoint_id='0', last_observation_id='rtk:1')


def test_automatic_phase_survives_edge_restart_without_resetting_arrival_budget(tmp_path):
    path=str(tmp_path/'edge.db')
    store=LocalStore(path)
    context=dict(task_execution_id='t1', state='paused', state_version=3,
        route_snapshot={'navigation_strategy':'imu_waypoint_auto'},
        navigation_status={'phase':'fine_stop','selected_anchor':'rtk'}, arrival_reapproach_attempts=1)
    store.save_task_context(context)
    store.close()
    restored=LocalStore(path)
    snapshot=restored.load_active_task_context()
    assert snapshot['navigation_status']==context['navigation_status']
    assert snapshot['arrival_reapproach_attempts']==1
    restored.close()


def test_automatic_source_requires_fresh_external_anchor_for_final_arrival():
    source=automatic_decision()
    assert automatic_source_ready(source, absolute=True)
    source.update(absolute_stable=False, anchor_age_seconds=8., phase='cruise',
                  inertial_active=True, inertial_elapsed_seconds=8., inertial_distance_m=3.)
    assert automatic_source_ready(source)
    assert not automatic_source_ready(source, absolute=True)
    source['reported_at_unix']-=2
    assert not automatic_source_ready(source)


def test_automatic_route_preserves_pass_through_and_docking():
    executor=object.__new__(TaskExecutor)
    executor.context=SimpleNamespace(route_snapshot={'navigation_strategy':'imu_waypoint_auto'}, task_execution_id='t1')
    assert executor._arrival_policy({'arrival_policy':'pass_through'}) == 'pass_through'
    assert executor._arrival_policy({'arrival_policy':'dock'}) == 'dock'
    assert executor._arrival_policy({'arrival_policy':'stop_and_confirm'}) == 'precision'


def test_automatic_arrival_cannot_use_a_body_only_prediction():
    executor=object.__new__(TaskExecutor)
    executor.context=SimpleNamespace(route_snapshot={'navigation_strategy':'imu_waypoint_auto'}, task_execution_id='t1')
    source=automatic_decision()
    executor.navigation=SimpleNamespace(localization_decision=lambda:source)
    assert executor._arrival_within_tolerance({},0)
    source['anchor_age_seconds']=1
    source['absolute_stable']=False
    assert not executor._arrival_within_tolerance({},0)


def test_automatic_position_and_heading_confirmations_are_separate():
    executor=object.__new__(TaskExecutor)
    executor.context=SimpleNamespace(route_snapshot={'navigation_strategy':'imu_waypoint_auto'}, task_execution_id='t1')
    source=automatic_decision()
    source['arrival_ready']=False
    executor.navigation=SimpleNamespace(localization_decision=lambda: source)
    assert executor._arrival_within_tolerance({},0)
    source['waypoint_id']='previous-point'
    assert not executor._arrival_within_tolerance({},0)


def test_fresh_body_predictions_do_not_count_as_new_external_observations():
    source=automatic_decision()
    first=TaskExecutor._arrival_sample_marker(SimpleNamespace(sampled_at='body-1'), source)
    second=TaskExecutor._arrival_sample_marker(SimpleNamespace(sampled_at='body-2'), source)
    assert first==second=='rtk:1'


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
