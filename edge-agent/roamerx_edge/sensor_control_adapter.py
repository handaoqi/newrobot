from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .config import SensorControlConfig
from .protocol import ProtocolError
from .sensor_parameters import LIDAR_PARAMETERS, load_yaml, ros_parameters, save_yaml, validate_parameters


class SensorControlAdapter:
    def __init__(self, config: SensorControlConfig) -> None:
        self.config = config

    def body_imu_capabilities(self) -> dict:
        completed = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", self.config.imu_ssh_host, "python3 -"],
            input=Path(__file__).with_name("body_imu_probe.py").read_text(),
            capture_output=True, text=True, timeout=30, check=False,
        )
        if completed.returncode:
            raise ProtocolError("IMU_QUERY_FAILED", (completed.stderr or completed.stdout)[-1000:])
        data = json.loads(completed.stdout)
        bmi = ros_parameters("/bmi088_publisher", [
            "topic", "frame_id", "publish_rate", "calibration.source", "calibration.intrinsics_calibrated",
            "calibration.temperature_calibrated", "mounting.calibrated", "calibration.accel_bias",
            "calibration.gyro_bias", "calibration.accel_matrix", "calibration.gyro_matrix",
            "covariance.accel_stddev", "covariance.gyro_stddev",
        ])
        data["bmi088"]["parameters"] = bmi["parameters"]
        data["bmi088"]["driver_available"] = bmi["available"]
        body = ros_parameters("/body_imu_bridge", ["source_topic", "output_topic", "frame_id"])
        data["icm42688p"]["parameters"] = body["parameters"]
        data["icm42688p"]["driver_available"] = body["available"]
        return data

    def lidar_capabilities(self) -> dict:
        device = json.loads(Path(self.config.lidar_device_config).read_text())
        runtime = ros_parameters("/livox_lidar_publisher", list(LIDAR_PARAMETERS) + ["frame_id", "user_config_path"])
        saved = load_yaml(self.config.lidar_settings_file).get("/livox_lidar_publisher", {}).get("ros__parameters", {})
        configured = {"publish_freq": 10.0, "qos_reliability": 0, "lidar_queue_size": 10, "imu_queue_size": 100, **saved}
        return {
            "model": "Livox MID-360", "identity_source": "driver_config",
            "ip": (device.get("lidar_configs") or [{}])[0].get("ip", ""),
            "driver_available": runtime["available"],
            "parameters": runtime["parameters"] if runtime["available"] else configured,
            "parameters_source": "driver_readback" if runtime["available"] else "startup_config",
            "descriptors": runtime["descriptors"],
            "publish_rates_hz": [5, 10, 20, 50],
            "point_topic": "/front_lidar", "frame_id": runtime["parameters"].get("frame_id", "livox_frame"),
            "imu": {"model": "ICM40609", "model_source": "manufacturer_specification", "axes": 6,
                    "nominal_rate_hz": 200, "rate_source": "manufacturer_specification",
                    "topic": "/front_lidar/imu", "accel_unit": "m/s^2", "gyro_unit": "rad/s",
                    "rate_configurable": False},
            "reference_url": "https://www.livoxtech.com/mid-360/specs",
        }

    def configure_lidar(self, settings: dict) -> dict:
        try:
            parameters = validate_parameters(settings.get("parameters", {}), "lidar")
        except ValueError as exc:
            raise ProtocolError("INVALID_SENSOR_PARAMETERS", str(exc)) from exc
        if not parameters:
            raise ProtocolError("INVALID_SENSOR_PARAMETERS", "No LiDAR parameters supplied")
        before = self.lidar_capabilities()
        saved = load_yaml(self.config.lidar_settings_file)
        node = saved.setdefault("/livox_lidar_publisher", {})
        node["ros__parameters"] = {**node.get("ros__parameters", {}), **parameters}
        save_yaml(self.config.lidar_settings_file, saved)
        changed = any(before["parameters"].get(name) != value for name, value in parameters.items())
        if before["driver_available"] and changed:
            self.restart("lidar_imu")
            actual = ros_parameters("/livox_lidar_publisher", list(parameters))["parameters"]
            if any(actual.get(name) != value for name, value in parameters.items()):
                raise ProtocolError("SENSOR_PARAMETERS_NOT_APPLIED", "LiDAR driver readback differs from saved parameters")
        return {"applied": before["driver_available"], "pending_start": not before["driver_available"],
                "parameters": parameters, "config_file": self.config.lidar_settings_file}

    def restart(self, sensor: str) -> dict:
        sensor = str(sensor or "").strip().lower()
        if sensor in {"lidar", "imu", "lidar_imu"}:
            canonical = "lidar_imu"
            script = self.config.lidar_restart_script
        elif sensor == "rtk":
            canonical = "rtk"
            script = self.config.rtk_restart_script
        else:
            raise ProtocolError("SENSOR_NOT_RESTARTABLE", f"unsupported sensor: {sensor}")

        path = Path(script)
        if not path.is_file():
            raise ProtocolError("SENSOR_CONTROL_UNAVAILABLE", f"sensor script not found: {path}")
        try:
            completed = subprocess.run(
                [str(path)],
                capture_output=True,
                text=True,
                timeout=max(5, int(self.config.command_timeout_seconds)),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProtocolError("SENSOR_RESTART_TIMEOUT", f"{canonical} restart timed out") from exc
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "sensor restart failed").strip()
            raise ProtocolError("SENSOR_RESTART_FAILED", message[-1000:])
        return {
            "sensor": canonical,
            "restarted": True,
            "message": (completed.stdout or "").strip()[-1000:],
        }
