import math
from types import SimpleNamespace

import pytest

from roamerx_body_imu_navigation.calibration import StationaryCalibration, gravity_in_body
from roamerx_body_imu_navigation.source_alignment import apply_alignment, map_alignment, rotate_covariance


def test_stationary_bias_and_clock_mapping_preserve_source_intervals():
    calibration = StationaryCalibration()
    epoch = 1795460000000000000
    for index in range(3002):
        stamp = epoch+index*1_000_000
        ready = calibration.add(stamp, stamp-2_240_000_000+(index % 5)*100_000,
                                (0.03, -0.04, 9.93), (0.003, -0.002, 0.004), (0, 0, 0, 1))
    assert ready
    assert calibration.mean == pytest.approx([0.03, -0.04, 0.12, 0.003, -0.002, 0.004])
    assert calibration.offset_ns == -2_240_000_000
    assert calibration.last_stamp == epoch+3001*1_000_000


def test_tilted_gravity_is_not_accelerometer_bias():
    q = (math.sin(0.15), 0, 0, math.cos(0.15))
    gravity = gravity_in_body(q)
    assert gravity == pytest.approx([0, math.sin(0.3)*9.81, math.cos(0.3)*9.81])
    calibration = StationaryCalibration(duration=0.01, min_samples=10)
    for index in range(12):
        calibration.add(1_000_000_000+index*1_000_000, 1_000_000_000+index*1_000_000,
                        gravity, (0, 0, 0), q)
    assert calibration.ready
    assert calibration.mean[:3] == pytest.approx([0, 0, 0])


def test_motion_and_source_restart_require_stationary_recalibration():
    calibration = StationaryCalibration(duration=0.01, min_samples=10)
    assert not calibration.add(1, 1, (0, 0, 9.81), (0, 0, 0.2), (0, 0, 0, 1))
    assert calibration.count == 0
    for index in range(12):
        calibration.add(1_000_000_000+index*1_000_000, 1_000_000_000+index*1_000_000,
                        (0, 0, 9.81), (0, 0, 0), (0, 0, 0, 1))
    assert calibration.ready
    assert not calibration.add(2_000_000_000, 2_000_000_000,
                               (0, 0, 9.81), (0, 0, 0), (0, 0, 0, 1))
    assert not calibration.ready
    assert calibration.count == 1


def test_invalid_orientation_is_rejected():
    with pytest.raises(ValueError):
        gravity_in_body((0, 0, 0, 0))


def pose(x, y, yaw):
    return SimpleNamespace(position=SimpleNamespace(x=x, y=y), orientation=SimpleNamespace(
        x=0, y=0, z=math.sin(yaw/2), w=math.cos(yaw/2)))


def test_one_time_map_alignment_preserves_independent_motion():
    alignment = map_alignment(pose(12, -4, math.pi/2), pose(2, 1, 0))
    assert apply_alignment(alignment, pose(2, 1, 0)) == pytest.approx((12, -4, math.pi/2))
    assert apply_alignment(alignment, pose(3, 1, 0)) == pytest.approx((12, -3, math.pi/2))


def test_alignment_rotates_position_and_yaw_cross_covariance():
    covariance = [0.0]*36
    covariance[0], covariance[7], covariance[35] = 1, 4, 0.1
    covariance[5] = covariance[30] = 0.2
    result = rotate_covariance(covariance, math.pi/2)
    assert result[0] == pytest.approx(4)
    assert result[7] == pytest.approx(1)
    assert result[11] == result[31] == pytest.approx(0.2)
