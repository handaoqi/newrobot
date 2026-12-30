from types import SimpleNamespace

import pytest

from roamerx_body_imu_navigation.imu_window import ImuWindow


def sample(ns, x, frame='bmi088_link'):
    return SimpleNamespace(header=SimpleNamespace(stamp=SimpleNamespace(sec=1, nanosec=ns), frame_id=frame),
        linear_acceleration=SimpleNamespace(x=x, y=0, z=9.81), angular_velocity=SimpleNamespace(x=0, y=0, z=0),
        linear_acceleration_covariance=[.01 if i % 4 == 0 else 0 for i in range(9)],
        angular_velocity_covariance=[.0001 if i % 4 == 0 else 0 for i in range(9)])


def test_mean_resampling_preserves_sensor_frame_and_midpoint_time_without_changing_input():
    window = ImuWindow()
    first = sample(0, -.1)
    assert window.add(first) is None
    assert window.add(sample(5_000_000, 0)) is None
    result = window.add(sample(10_000_000, .1))
    assert result.linear_acceleration.x == pytest.approx(0)
    assert result.header.stamp.nanosec == 5_000_000
    assert result.header.frame_id == 'bmi088_link'
    assert result.linear_acceleration_covariance[0] == pytest.approx(.01/3)
    assert first.linear_acceleration.x == -.1


def test_gap_clock_restart_and_frame_changes_never_blend_unrelated_samples():
    window = ImuWindow()
    window.add(sample(0, 100))
    assert window.add(sample(300_000_000, 0)) is None
    assert window.add(sample(301_000_000, 0, 'different_frame')) is None
    assert window.add(sample(0, 0)) is None
    result = window.add(sample(10_000_000, 0))
    assert result.linear_acceleration.x == 0
