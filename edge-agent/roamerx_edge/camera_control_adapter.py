from __future__ import annotations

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
        return self._systemctl(action, self.config.camera_service)

    def set_realsense(self, enabled: bool) -> dict:
        script = Path(self.config.realsense_script)
        if not script.is_file():
            raise ProtocolError(
                "REALSENSE_CONTROL_UNAVAILABLE", f"realsense script not found: {script}"
            )
        if enabled:
            # The start path probes topics for up to ~45s. Launch it detached so
            # the command returns promptly; the script is idempotent and
            # lock-guarded, and its internal `setsid` keeps the driver alive
            # even after the Edge process restarts.
            subprocess.Popen(
                [str(script), "start"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"realsense": "starting"}
        completed = subprocess.run(
            [str(script), "stop"],
            capture_output=True,
            text=True,
            timeout=max(30, int(self.config.command_timeout_seconds)),
            check=False,
        )
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "realsense stop failed").strip()
            raise ProtocolError("REALSENSE_CONTROL_FAILED", message[-1000:])
        return {"realsense": "stopped"}

    def _systemctl(self, action: str, unit: str) -> dict:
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
        return {"camera": "started" if action == "start" else "stopped"}
