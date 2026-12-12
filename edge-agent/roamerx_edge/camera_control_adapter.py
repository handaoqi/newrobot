from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path

from .config import CameraControlConfig
from .protocol import ProtocolError
from .sensor_parameters import (
    REALSENSE_PARAMETERS, REALSENSE_STREAM_PARAMETERS, load_yaml,
    ros_parameters, save_yaml, validate_parameters,
)


class CameraControlAdapter:
    """Start/stop the live video pusher and the RealSense depth driver."""

    def __init__(self, config: CameraControlConfig) -> None:
        self.config = config

    def set_camera(self, enabled: bool) -> dict:
        action = "start" if enabled else "stop"
        return self._systemctl(action, self.config.camera_service, "camera")

    def set_realsense(self, enabled: bool) -> dict:
        action = "start" if enabled else "stop"
        return self._systemctl(action, self.config.realsense_service, "realsense")

    def realsense_capabilities(self) -> dict:
        """Read SDK metadata/profiles without stopping or opening sensor streams."""
        completed = subprocess.run(
            [self.config.realsense_enumerate_tool], capture_output=True, text=True,
            timeout=max(30, int(self.config.command_timeout_seconds)), check=False,
        )
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "rs-enumerate-devices failed").strip()
            raise ProtocolError("REALSENSE_CAPABILITIES_FAILED", message[-1000:])
        profiles = _parse_realsense_profiles(completed.stdout)
        profiles["model"] = _realsense_model(completed.stdout)
        info = dict(re.findall(r"^\s*([^:\n]+?)\s*:\s*(.*?)\s*$", completed.stdout, re.MULTILINE))
        profiles.update({
            "serial": info.get("Serial Number", ""),
            "firmware": info.get("Firmware Version", ""),
            "usb_type": info.get("Usb Type Descriptor", ""),
        })
        runtime = ros_parameters("/camera", list(REALSENSE_PARAMETERS) + REALSENSE_STREAM_PARAMETERS)
        parameters = runtime["parameters"]
        profiles["parameters"] = parameters
        profiles["descriptors"] = runtime["descriptors"]
        match = re.fullmatch(r"(\d+)x(\d+)x(\d+)", parameters.get("rgb_camera.color_profile", ""))
        profiles["current"] = dict(zip(("width", "height", "fps"), map(int, match.groups()))) if match else None
        profiles["imu"] = {
            "model": info.get("Imu Type", ""),
            "available": bool(profiles["motion_profiles"]),
            "driver_available": "enable_accel" in parameters and "enable_gyro" in parameters,
            "status": "available" if profiles["motion_profiles"] else "not_enumerated",
            "accel_rates_hz": sorted({p["fps"] for p in profiles["motion_profiles"] if p["stream"] == "Accel"}),
            "gyro_rates_hz": sorted({p["fps"] for p in profiles["motion_profiles"] if p["stream"] == "Gyro"}),
            "accel_topic": "/camera/accel/sample", "gyro_topic": "/camera/gyro/sample",
            "combined_topic": "/camera/imu", "accel_unit": "m/s^2", "gyro_unit": "rad/s",
        }
        return profiles

    def configure_realsense(self, settings: dict) -> dict:
        try:
            requested = validate_parameters(settings.get("parameters", {}), "realsense")
        except ValueError as exc:
            raise ProtocolError("INVALID_SENSOR_PARAMETERS", str(exc)) from exc
        capabilities = self.realsense_capabilities()
        current = capabilities["parameters"]
        if not capabilities["imu"]["available"] and (requested.get("enable_accel") or requested.get("enable_gyro")):
            raise ProtocolError("REALSENSE_IMU_UNAVAILABLE", "IMU motion module is not enumerated by librealsense")
        for key, target in {
            "depth": "enable_depth", "color": "enable_color", "infra": "enable_infra1",
            "aligned_depth": "align_depth.enable", "pointcloud": "pointcloud__neon_.enable",
        }.items():
            if key in settings:
                requested[target] = settings[key]
        if "infra" in settings:
            requested["enable_infra2"] = settings["infra"]
        if "emitter" in settings:
            requested["depth_module.emitter_enabled"] = int(settings["emitter"])
        width, height, fps = (settings.get(key, 0) for key in ("width", "height", "fps"))
        if any((width, height, fps)):
            if not all(isinstance(value, int) and not isinstance(value, bool) and value > 0 for value in (width, height, fps)):
                raise ProtocolError("INVALID_SENSOR_PARAMETERS", "Complete positive width, height and fps are required")
            for enabled, stream, parameter in [
                ("color", "Color", "rgb_camera.color_profile"),
                ("depth", "Depth", "depth_module.depth_profile"),
                ("infra", "Infrared 1", "depth_module.infra_profile"),
            ]:
                if settings.get(enabled, True):
                    if not any(p["stream"] == stream and p["width"] == width and p["height"] == height and p["fps"] == fps for p in capabilities["profiles"]):
                        raise ProtocolError("UNSUPPORTED_SENSOR_PROFILE", f"{stream} does not support {width}x{height}x{fps}")
                    requested[parameter] = f"{width}x{height}x{fps}"
        for name, profile in (("accel_fps", "accel_rates_hz"), ("gyro_fps", "gyro_rates_hz")):
            if requested.get(name, 0) and requested[name] not in capabilities["imu"][profile]:
                raise ProtocolError("UNSUPPORTED_SENSOR_PROFILE", f"Unsupported {name}")
        changed = {key: value for key, value in requested.items() if current.get(key) != value}
        enabled = settings.get("enabled", True)
        applied = False
        if current and enabled:
            response = ros_parameters("/camera", list(current), changed)
            actual = response["parameters"]
            if any(actual.get(key) != value for key, value in requested.items()):
                raise ProtocolError("SENSOR_PARAMETERS_NOT_APPLIED", "ROS readback differs from requested parameters")
            applied = True
        merged = {**load_yaml(self.config.realsense_base_config), **load_yaml(self.config.realsense_settings_file), **requested}
        save_yaml(self.config.realsense_settings_file, merged)
        outcome = self.set_realsense(enabled)
        if enabled and not applied:
            actual = ros_parameters("/camera", list(requested))["parameters"]
            if any(actual.get(key) != value for key, value in requested.items()):
                raise ProtocolError("SENSOR_PARAMETERS_NOT_APPLIED", "Driver has not applied the saved configuration")
            applied = True
        return {**outcome, "applied": applied, "parameters": requested, "config_file": self.config.realsense_settings_file}

    def camera_capabilities(self) -> dict:
        """Read the camera and sensor on RK3588 over SSH, independently of RTSP."""
        command = shlex.join([
            "python3", "-", self.config.camera_device, self.config.camera_sensor_device,
        ])
        completed = subprocess.run(
            [
                "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                self.config.camera_ssh_host, command,
            ],
            input=Path(__file__).with_name("rk3588_camera_probe.py").read_text(),
            capture_output=True,
            text=True,
            timeout=max(30, int(self.config.command_timeout_seconds)),
            check=False,
        )
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "Camera SSH query failed").strip()
            raise ProtocolError("CAMERA_CAPABILITIES_FAILED", message[-1000:])
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise ProtocolError("CAMERA_CAPABILITIES_FAILED", "Camera SSH query returned invalid JSON") from exc
        result["source_rtsp"] = self.config.video_source
        return result

    def _current_realsense_profile(self) -> dict | None:
        """Read the active color profile before enumeration stops the driver."""
        try:
            completed = subprocess.run(
                ["ros2", "param", "get", "/camera", "rgb_camera.color_profile"],
                capture_output=True,
                text=True,
                timeout=max(15, int(self.config.command_timeout_seconds)),
                check=False,
            )
            match = re.search(r"(\d+)x(\d+)x(\d+)", completed.stdout or "")
            if completed.returncode == 0 and match and all(int(value) > 0 for value in match.groups()):
                return {
                    "width": int(match.group(1)),
                    "height": int(match.group(2)),
                    "fps": int(match.group(3)),
                }
        except (OSError, subprocess.TimeoutExpired):
            return None
        return None

    def _systemctl(self, action: str, unit: str, label: str) -> dict:
        completed = subprocess.run(
            ["sudo", "systemctl", action, unit],
            capture_output=True,
            text=True,
            timeout=max(30, int(self.config.command_timeout_seconds)),
            check=False,
        )
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or f"systemctl {action} failed").strip()
            raise ProtocolError("CAMERA_CONTROL_FAILED", message[-1000:])
        return {label: "started" if action == "start" else "stopped"}


def _parse_realsense_profiles(text: str) -> dict:
    """Parse `rs-enumerate-devices` output into distinct resolutions and fps."""
    resolutions = []
    fps = []
    profiles = []
    motion_profiles = []
    for line in text.splitlines():
        motion = re.match(r"^\s*(Accel|Gyro)\s+.*?@\s*([\d/]+)\s+Hz", line)
        if motion:
            motion_profiles.extend({"stream": motion.group(1), "fps": int(rate)} for rate in motion.group(2).split("/"))
            continue
        match = re.match(r"^\s*\w+(?:\s+\d+)?\s+(\d+)x(\d+)\s+\w+\s+@\s+([\d/]+)\s+Hz", line)
        if not match:
            continue
        width, height = int(match.group(1)), int(match.group(2))
        entry = {"width": width, "height": height}
        if entry not in resolutions:
            resolutions.append(entry)
        for value in match.group(3).split("/"):
            fps_value = int(value)
            if fps_value not in fps:
                fps.append(fps_value)
            stream = re.match(r"^\s*(\w+(?:\s+\d+)?)\s+\d+x", line).group(1)
            profiles.append({"stream": stream, "width": width, "height": height, "fps": fps_value})
    resolutions.sort(key=lambda item: (item["width"], item["height"]))
    fps.sort()
    return {"resolutions": resolutions, "fps": fps, "profiles": profiles, "motion_profiles": motion_profiles}


def _realsense_model(text: str) -> str:
    match = re.search(r"^\s*Name\s*:\s*(\S.*?)\s*$", text, re.MULTILINE)
    return match.group(1).strip() if match else ""
