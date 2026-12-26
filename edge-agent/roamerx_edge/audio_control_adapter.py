from __future__ import annotations

import subprocess
import shlex
import json
import re

from .config import AudioControlConfig
from .protocol import ProtocolError


def bluetooth_audio_payload(snapshot: dict) -> dict:
    return {
        "bluetooth_3588": {key: value for key, value in snapshot.items() if key != "speaker"},
        "speaker_3588_bluetooth": snapshot.get("speaker") or {"online": False, "volume_percent": None},
    }


class AudioControlAdapter:
    def __init__(self, config: AudioControlConfig) -> None:
        self.config = config

    def set_volume(self, target: str, volume: int) -> dict:
        volume = max(0, min(100, int(volume)))
        if target == "speaker_3588_bluetooth":
            return {"target": target, "volume": volume, **self.bluetooth("volume", volume=volume)}
        if target == "speaker_3588":
            configured_sink = shlex.quote(self.config.remote_sink)
            command = (
                f"configured={configured_sink}; "
                "if pactl get-sink-volume \"$configured\" >/dev/null 2>&1; then sink=$configured; "
                "else sink=$(pactl list short sinks | awk '$2 ~ /usb-/ {print $2; exit}'); fi; "
                "test -n \"$sink\" && "
                "pactl set-sink-mute \"$sink\" 0 && "
                f"pactl set-sink-volume \"$sink\" {volume}%"
            )
            completed = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", self.config.remote_host, command],
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.config.command_timeout_seconds,
            )
        elif target == "speaker_nx":
            command = (
                "card=$(awk '/USB-Audio/{print $1; exit}' /proc/asound/cards); "
                "test -n \"$card\"; controls=$(amixer -c \"$card\" scontrols); "
                "control=$(printf '%s\\n' \"$controls\" | sed -n \"s/^Simple mixer control '\\([^']*\\)'.*/\\1/p\" "
                "| grep -E '^(PCM|Playback Feature Unit)$' | head -n1); "
                f"test -n \"$control\" && amixer -c \"$card\" sset \"$control\" {volume}% unmute"
            )
            completed = subprocess.run(
                ["bash", "-lc", command],
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.config.command_timeout_seconds,
            )
        else:
            raise ProtocolError("INVALID_AUDIO_TARGET", target)
        result = {
            "target": target,
            "volume": volume,
            "returncode": completed.returncode,
            "stdout": completed.stdout[-2000:],
            "stderr": completed.stderr[-2000:],
        }
        if completed.returncode != 0:
            raise ProtocolError("AUDIO_CONTROL_FAILED", result["stderr"] or result["stdout"])
        return result

    def bluetooth(self, operation: str, address: str = "", *, volume: int | None = None) -> dict:
        if operation not in {"status", "scan", "connect", "disconnect", "volume"}:
            raise ProtocolError("INVALID_BLUETOOTH_OPERATION", operation)
        arguments = ["python3", self.config.bluetooth_helper, "--action", operation]
        if operation in {"connect", "disconnect"}:
            address = address.upper()
            if not re.fullmatch(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}", address):
                raise ProtocolError("INVALID_BLUETOOTH_ADDRESS", "invalid Bluetooth address")
            arguments.extend(["--address", address])
        if volume is not None:
            arguments.extend(["--volume", str(max(0, min(100, int(volume))))])
        completed = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", self.config.remote_host,
             shlex.join(arguments)],
            capture_output=True, text=True, check=False,
            timeout=self.config.bluetooth_timeout_seconds,
        )
        try:
            snapshot = json.loads(completed.stdout)
            if not isinstance(snapshot, dict):
                raise ValueError("expected Bluetooth status object")
        except (ValueError, TypeError) as exc:
            raise ProtocolError("BLUETOOTH_CONTROL_FAILED", completed.stderr[-1000:] or str(exc)) from exc
        if completed.returncode:
            raise ProtocolError("BLUETOOTH_CONTROL_FAILED", str(snapshot.get("error") or "Bluetooth operation failed"))
        return bluetooth_audio_payload(snapshot)
