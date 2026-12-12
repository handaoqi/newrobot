from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
from pathlib import Path

import yaml

from .protocol import ProtocolError


REALSENSE_PARAMETERS = {
    "enable_accel": bool, "enable_gyro": bool,
    "accel_fps": int, "gyro_fps": int, "unite_imu_method": int,
    "linear_accel_cov": float, "angular_velocity_cov": float,
    "hold_back_imu_for_frames": bool,
}
LIDAR_PARAMETERS = {
    "publish_freq": float, "qos_reliability": int,
    "lidar_queue_size": int, "imu_queue_size": int,
}
REALSENSE_STREAM_PARAMETERS = [
    "enable_color", "enable_depth", "enable_infra1", "enable_infra2",
    "align_depth.enable", "pointcloud__neon_.enable", "depth_module.emitter_enabled",
    "rgb_camera.color_profile", "depth_module.depth_profile", "depth_module.infra_profile",
]


def validate_parameters(value: object, kind: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError("parameters must be an object")
    allowed = REALSENSE_PARAMETERS if kind == "realsense" else LIDAR_PARAMETERS
    result = {}
    for name, item in value.items():
        expected = allowed.get(name)
        if expected is None:
            raise ValueError(f"Unsupported parameter: {name}")
        if expected is bool:
            if not isinstance(item, bool):
                raise ValueError(f"{name} must be boolean")
        elif isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            raise ValueError(f"{name} must be finite numeric")
        elif expected is int and int(item) != item:
            raise ValueError(f"{name} must be integer")
        elif name in {"accel_fps", "gyro_fps"} and not 0 <= item <= 2000:
            raise ValueError(f"{name} must be between 0 and 2000")
        elif name == "unite_imu_method" and item not in {0, 1, 2}:
            raise ValueError("unite_imu_method must be 0, 1 or 2")
        elif name.endswith("_cov") and item < 0:
            raise ValueError(f"{name} must be nonnegative")
        elif name == "publish_freq" and item not in {5, 10, 20, 50}:
            raise ValueError("publish_freq must be 5, 10, 20 or 50 Hz")
        elif name == "qos_reliability" and item not in {0, 1}:
            raise ValueError("qos_reliability must be 0 or 1")
        elif name.endswith("queue_size") and not 1 <= item <= 10000:
            raise ValueError(f"{name} must be between 1 and 10000")
        result[name] = expected(item)
    return result


def ros_parameters(node: str, names: list[str], values: dict | None = None) -> dict:
    completed = subprocess.run(
        ["/usr/bin/python3", str(Path(__file__).with_name("ros_sensor_parameters.py"))],
        input=json.dumps({"node": node, "names": names, "values": values or {}}),
        capture_output=True, text=True, timeout=35, check=False,
    )
    if completed.returncode:
        raise ProtocolError("SENSOR_PARAMETERS_FAILED", (completed.stderr or completed.stdout)[-1500:])
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise ProtocolError("SENSOR_PARAMETERS_FAILED", "Invalid ROS parameter response") from exc


def load_yaml(path: str) -> dict:
    file = Path(path)
    return (yaml.safe_load(file.read_text()) or {}) if file.is_file() else {}


def save_yaml(path: str, value: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
    try:
        with os.fdopen(descriptor, "w") as output:
            yaml.safe_dump(value, output, sort_keys=False)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
