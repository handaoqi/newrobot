from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path

from .config import CameraControlConfig
from .protocol import ProtocolError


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
        """Enumerate supported resolutions/fps. Needs exclusive device access,
        so the driver is briefly stopped around the enumeration."""
        current = self._current_realsense_profile()
        self._systemctl("stop", self.config.realsense_service, "realsense")
        try:
            completed = subprocess.run(
                [self.config.realsense_enumerate_tool],
                capture_output=True,
                text=True,
                timeout=max(30, int(self.config.command_timeout_seconds)),
                check=False,
            )
        finally:
            self._systemctl("start", self.config.realsense_service, "realsense")
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "rs-enumerate-devices failed").strip()
            raise ProtocolError("REALSENSE_CAPABILITIES_FAILED", message[-1000:])
        profiles = _parse_realsense_profiles(completed.stdout)
        profiles["model"] = _realsense_model(completed.stdout)
        profiles["current"] = current
        return profiles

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
    for line in text.splitlines():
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
    resolutions.sort(key=lambda item: (item["width"], item["height"]))
    fps.sort()
    return {"resolutions": resolutions, "fps": fps}


def _realsense_model(text: str) -> str:
    match = re.search(r"^\s*Name\s*:\s*(\S.*?)\s*$", text, re.MULTILINE)
    return match.group(1).strip() if match else "RealSense D435I"
