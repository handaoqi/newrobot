import math

from roamerx_body_imu_navigation.stationary import StationaryWindow


def test_quiet_bias_corrected_imu_requires_a_full_window():
    gate = StationaryWindow()
    for index in range(100):
        assert not gate.add(index*.01, (.01, -.01, .02), (.001, 0, .001))
    assert gate.add(1.0, (.01, -.01, .02), (.001, 0, .001))
    for index in range(101, 500):
        assert gate.add(index*.01, (.01, -.01, .02), (.001, 0, .001))
    assert len(gate.samples) <= 103


def test_motion_source_gaps_and_nonfinite_data_clear_stationary_evidence():
    for acceleration, gyro in [((.2, 0, 0), (0, 0, 0)), ((0, 0, 0), (0, 0, .1)),
                               ((math.nan, 0, 0), (0, 0, 0))]:
        gate = StationaryWindow()
        for index in range(120):
            gate.add(index*.01, (0, 0, 0), (0, 0, 0))
        assert not gate.add(1.2, acceleration, gyro)
        assert not gate.add(1.21, (0, 0, 0), (0, 0, 0))
        assert not gate.add(2.0, (0, 0, 0), (0, 0, 0))
        assert not gate.add(1.0, (0, 0, 0), (0, 0, 0))
