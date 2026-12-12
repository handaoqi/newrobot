import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from roamerx_edge.camera_control_adapter import CameraControlAdapter
from roamerx_edge.config import CameraControlConfig, SensorControlConfig
from roamerx_edge.protocol import ProtocolError
from roamerx_edge.sensor_control_adapter import SensorControlAdapter
from roamerx_edge.sensor_parameters import validate_parameters


@pytest.mark.parametrize("kind,parameters", [
    ("lidar", {"publish_freq": 800}), ("lidar", {"qos_reliability": True}),
    ("lidar", {"imu_queue_size": 0}), ("realsense", {"enable_accel": 1}),
    ("realsense", {"gyro_fps": 200.5}), ("realsense", {"linear_accel_cov": float("nan")}),
    ("realsense", {"unite_imu_method": 3}), ("realsense", {"unknown": 1}),
])
def test_invalid_sensor_parameters_are_rejected(kind, parameters):
    with pytest.raises(ValueError):
        validate_parameters(parameters, kind)


def test_realsense_reports_bmi085_without_fabricating_motion_support():
    adapter = CameraControlAdapter(CameraControlConfig())
    sdk = "Name : RealSense D435I\nImu Type : BMI085\nSerial Number : test-serial\nFirmware Version : 5.15.1.55\nDepth 640x480 Z16 @ 15/30 Hz"
    with patch("roamerx_edge.camera_control_adapter.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=sdk)), patch(
        "roamerx_edge.camera_control_adapter.ros_parameters", return_value={"available": True, "parameters": {}, "descriptors": {}}
    ), patch.object(adapter, "_systemctl") as control:
        result = adapter.realsense_capabilities()
    assert result["imu"]["model"] == "BMI085"
    assert result["imu"]["available"] is False
    assert result["imu"]["accel_rates_hz"] == []
    assert result["serial"] == "test-serial"
    control.assert_not_called()


def test_unsupported_motion_enable_never_changes_runtime_or_files(tmp_path):
    target = tmp_path / "realsense.yaml"
    adapter = CameraControlAdapter(CameraControlConfig(realsense_settings_file=str(target)))
    with patch.object(adapter, "realsense_capabilities", return_value={"parameters": {}, "imu": {"available": False}}), pytest.raises(ProtocolError, match="not enumerated"):
        adapter.configure_realsense({"parameters": {"enable_accel": True}})
    assert not target.exists()


def test_realsense_applies_and_reads_back_before_persisting(tmp_path):
    target = tmp_path / "realsense.yaml"
    adapter = CameraControlAdapter(CameraControlConfig(realsense_settings_file=str(target), realsense_base_config=str(tmp_path / "base.yaml")))
    with patch.object(adapter, "realsense_capabilities", return_value={"parameters": {"linear_accel_cov": 0.01}, "imu": {"available": False}}), patch(
        "roamerx_edge.camera_control_adapter.ros_parameters", return_value={"parameters": {"linear_accel_cov": 0.02}}
    ) as update, patch.object(adapter, "set_realsense", return_value={"realsense": "started"}):
        outcome = adapter.configure_realsense({"parameters": {"linear_accel_cov": 0.02}})
    assert outcome["applied"] is True
    assert update.call_args.args[2] == {"linear_accel_cov": 0.02}
    assert yaml.safe_load(target.read_text())["linear_accel_cov"] == 0.02


def test_realsense_rejected_readback_is_not_persisted(tmp_path):
    target = tmp_path / "realsense.yaml"
    adapter = CameraControlAdapter(CameraControlConfig(realsense_settings_file=str(target)))
    with patch.object(adapter, "realsense_capabilities", return_value={"parameters": {"linear_accel_cov": 0.01}, "imu": {"available": False}}), patch(
        "roamerx_edge.camera_control_adapter.ros_parameters", return_value={"parameters": {"linear_accel_cov": 0.01}}
    ), pytest.raises(ProtocolError, match="readback"):
        adapter.configure_realsense({"parameters": {"linear_accel_cov": 0.02}})
    assert not target.exists()


def test_stopped_lidar_saves_for_next_start_without_starting_sensor(tmp_path):
    target = tmp_path / "lidar.yaml"
    device = tmp_path / "device.json"
    device.write_text(json.dumps({"lidar_configs": [{"ip": "192.168.123.20"}]}))
    adapter = SensorControlAdapter(SensorControlConfig(lidar_settings_file=str(target), lidar_device_config=str(device)))
    with patch("roamerx_edge.sensor_control_adapter.ros_parameters", return_value={"available": False, "parameters": {}, "descriptors": {}}), patch.object(adapter, "restart") as restart:
        outcome = adapter.configure_lidar({"parameters": {"publish_freq": 20}})
    assert outcome["pending_start"] is True
    assert outcome["applied"] is False
    restart.assert_not_called()
    assert yaml.safe_load(target.read_text())["/livox_lidar_publisher"]["ros__parameters"]["publish_freq"] == 20


def test_body_imu_query_combines_board_readback_and_uncalibrated_ros_profile():
    adapter = SensorControlAdapter(SensorControlConfig())
    board = {"icm42688p": {"model": "ICM-42688-P", "reported_hz": 994.0},
             "bmi088": {"model": "BMI088", "accel_range_g": 6, "accel_odr_hz": 800, "gyro_odr_hz": 1000}}
    def parameters(node, names):
        return {"available": True, "parameters": {"calibration.intrinsics_calibrated": False, "publish_rate": 800.0}
                if node == "/bmi088_publisher" else {"source_topic": "attitude_data"}}
    with patch("roamerx_edge.sensor_control_adapter.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=json.dumps(board))), patch(
        "roamerx_edge.sensor_control_adapter.ros_parameters", side_effect=parameters
    ), patch.object(adapter, "restart") as restart:
        result = adapter.body_imu_capabilities()
    assert result["bmi088"]["parameters"]["calibration.intrinsics_calibrated"] is False
    assert result["bmi088"]["accel_odr_hz"] == 800
    assert result["icm42688p"]["parameters"]["source_topic"] == "attitude_data"
    restart.assert_not_called()
