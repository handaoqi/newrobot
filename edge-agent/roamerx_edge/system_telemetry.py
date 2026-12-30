from __future__ import annotations

import glob
import json
import logging
import re
import shlex
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import AudioControlConfig, ChargeControlConfig, TelemetryConfig
from .audio_control_adapter import bluetooth_audio_payload
from .telemetry_collector import TelemetryCollector
from .modem_probe import parse_cells


LOGGER = logging.getLogger(__name__)

_GIB = 1024 ** 3


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str


def _run(command: list[str], timeout: float) -> CommandResult:
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return CommandResult(completed.returncode, completed.stdout)


class SystemTelemetryProbe:
    def __init__(
        self,
        config: TelemetryConfig,
        telemetry: TelemetryCollector,
        charge_config: ChargeControlConfig | None = None,
        runner: Callable[[list[str], float], CommandResult] = _run,
        audio_config: AudioControlConfig | None = None,
    ) -> None:
        self.config = config
        self.telemetry = telemetry
        self.charge_config = charge_config or ChargeControlConfig()
        self.runner = runner
        self.audio_config = audio_config or AudioControlConfig()
        self._power_poll_lock = threading.Lock()
        self._modem_identity = {}

    def poll(self, *, include_power: bool = True) -> None:
        if include_power:
            try:
                self.poll_power()
            except Exception:
                LOGGER.warning("failed to read battery telemetry", exc_info=True)
        try:
            self._poll_network()
        except Exception:
            LOGGER.warning("failed to read cellular telemetry", exc_info=True)
        try:
            self._poll_audio()
        except Exception:
            LOGGER.warning("failed to read audio telemetry", exc_info=True)
        try:
            self._poll_storage()
        except Exception:
            LOGGER.warning("failed to read storage telemetry", exc_info=True)

    def poll_power(self) -> dict:
        """Refresh only BMS/dock telemetry and return the new snapshot."""
        with self._power_poll_lock:
            self._poll_power()
            return self.telemetry.latest_power() or {}

    def _poll_storage(self) -> None:
        """Report free space, plus whatever retention last deleted.

        This deliberately does not walk the bag and map trees - that costs
        hundreds of stat calls on every probe interval. Occupancy comes from
        statvfs, and the per-session detail comes from the report
        mapping_rosbag.sh already wrote when it pruned.
        """
        probe = Path(self.config.storage_probe_path).expanduser()
        payload: dict = {"path": str(probe), "available": False}
        try:
            usage = shutil.disk_usage(probe)
        except OSError as exc:
            payload["error"] = str(exc)
            self.telemetry.on_storage(payload)
            return
        payload.update(
            available=True,
            total_bytes=usage.total,
            used_bytes=usage.used,
            free_bytes=usage.free,
            free_gib=round(usage.free / _GIB, 2),
            used_percent=round(usage.used / usage.total * 100, 1) if usage.total else None,
        )
        retention = self._latest_retention_report()
        if retention:
            payload["last_retention"] = retention
        self.telemetry.on_storage(payload)

    def _latest_retention_report(self) -> dict | None:
        """Summarise the most recent retention pass across all bag roots."""
        newest: dict | None = None
        newest_at = 0.0
        for path in sorted(glob.glob(self.config.storage_retention_report_glob)):
            try:
                report = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                # A half-written or corrupt report is not worth an alarm; the
                # occupancy numbers above are the part that matters.
                continue
            generated_at = float(report.get("generated_at_unix") or 0.0)
            if generated_at < newest_at:
                continue
            deleted = [
                {
                    "path": entry.get("path"),
                    "size_bytes": entry.get("size_bytes"),
                    "reason": entry.get("reason"),
                }
                for root in report.get("roots", [])
                for entry in root.get("deleted", [])
            ]
            newest_at = generated_at
            newest = {
                "report_path": path,
                "generated_at_unix": generated_at,
                "applied": bool(report.get("applied")),
                "reclaimed_bytes": report.get("reclaimed_bytes", 0),
                "failed_count": report.get("failed_count", 0),
                # Bounded: a pass that removes dozens of sessions must not turn
                # every status message into a manifest of them.
                "deleted_count": len(deleted),
                "deleted": deleted[:10],
            }
        return newest

    def _poll_power(self) -> None:
        result = self.runner(
            [
                "ssh",
                "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=3",
                self.config.battery_ssh_host,
                "timeout 4 ecal_mon_cli --proto power_mcu/bms_info -c 1 2>/dev/null; "
                "echo __PILE_STATUS_JSON__; "
                f"sudo -n {shlex.quote(self.charge_config.status_probe_path)}",
            ],
            12,
        )
        values = {
            key: int(value)
            for key, value in re.findall(
                r"^(power|volt|current|temp|error):\s*(-?\d+)\s*$",
                result.stdout,
                flags=re.MULTILINE,
            )
        }
        if "power" not in values:
            raise RuntimeError(f"battery output unavailable (rc={result.returncode})")
        current_ma = values.get("current")
        if current_ma is not None and current_ma >= 2**31:
            current_ma -= 2**32
        dock = {"charger_controller_active": None, "charger_controller_mode": "unknown",
                "charger_backend": "unknown", "dock_feedback_valid": False,
                "dock_contact_confirmed": None, "bluetooth_connected": None,
                "charge_pin": None, "negative_contact": None, "positive_contact": None}
        try:
            raw = result.stdout.partition("__PILE_STATUS_JSON__\n")[2]
            value = json.loads(raw)
            if isinstance(value, dict):
                dock.update(value)
        except (ValueError, TypeError):
            LOGGER.warning("charge controller status unavailable; retaining BMS only")
        charging = bool(
            current_ma is not None
            and current_ma >= self.config.charging_current_threshold_ma
        )
        charger_confirmed = dock.get("dock_feedback_valid") is True and dock.get("dock_contact_confirmed") is True
        charging_requested = (
            dock.get("charger_controller_mode") == "legacy" and dock.get("legacy_charge_module") == "lying"
        ) or (dock.get("arc_platform_active") and dock.get("arc_dock_state") == 2)
        temperature_c = round(values["temp"] / 1000, 1) if "temp" in values else None
        bms_error_code = values.get("error")
        thermal_protection_by_bms = bms_error_code == 1034
        thermal_protection_by_temperature = bool(
            temperature_c is not None
            and temperature_c >= self.config.charging_overheat_threshold_c
        )
        thermal_protection = bool(
            charging_requested
            and charger_confirmed
            and not charging
            and (thermal_protection_by_bms or thermal_protection_by_temperature)
        )
        if charging:
            charge_state = "charging"
        elif thermal_protection:
            charge_state = "thermal_protection"
        elif charging_requested and charger_confirmed:
            charge_state = "waiting"
        elif dock.get("charger_controller_active"):
            charge_state = "ready"
        else:
            charge_state = "disconnected"
        self.telemetry.on_battery(
            values["power"],
            charging,
            percentage_is_fraction=False,
            voltage_v=round(values["volt"] / 1000, 2) if "volt" in values else None,
            current_a=round(current_ma / 1000, 2) if current_ma is not None else None,
            temperature_c=temperature_c,
            error_code=bms_error_code,
            source="power_mcu/bms_info",
            **dock,
            charging_requested=charging_requested,
            charge_state=charge_state,
            thermal_protection=thermal_protection,
            thermal_protection_source=(
                "bms_error_1034" if thermal_protection_by_bms
                else "temperature_threshold" if thermal_protection_by_temperature
                else ""
            ),
            charging_overheat_threshold_c=self.config.charging_overheat_threshold_c,
            full_battery_percent=self.charge_config.full_battery_percent,
            low_battery_start_percent=self.charge_config.low_battery_start_percent,
            low_battery_confirmation_samples=self.charge_config.low_battery_confirmation_samples,
            rated_capacity_wh=self.config.battery_rated_capacity_wh,
            remaining_energy_wh=round(
                self.config.battery_rated_capacity_wh * max(0, min(100, values["power"])) / 100, 1
            ),
            remaining_energy_estimated=True,
        )

    def _poll_network(self) -> None:
        command = ["python3", "-m", "roamerx_edge.modem_probe", self.config.modem_at_device]
        if not self._modem_identity:
            command.append("--identity")
        result = self.runner(command, 4)
        csq_match = re.search(r"\+CSQ:\s*(\d+),", result.stdout)
        network_match = re.search(r'\+QNWINFO:\s*"([^"]+)"', result.stdout)
        if not csq_match and not network_match:
            raise RuntimeError(f"cellular output unavailable (rc={result.returncode})")
        csq = int(csq_match.group(1)) if csq_match else None
        signal_percent = None if csq is None or csq == 99 else round(min(csq, 31) * 100 / 31)
        raw_type = network_match.group(1) if network_match else ""
        network_type = {"NR5G-SA": "5G SA", "NR5G-NSA": "5G NSA",
                        "FDD LTE": "4G LTE", "TDD LTE": "4G LTE"}.get(raw_type, raw_type or "蜂窝网络")
        cells = parse_cells(result.stdout)
        firmware = re.search(r"RG255[A-Z0-9_]*R\d+[A-Z0-9_.]*", result.stdout)
        if firmware:
            self._modem_identity["firmware"] = firmware.group(0)
        self._modem_identity.setdefault("model", "Quectel RG255AA-CN")
        self.telemetry.on_network(
            network_type, signal_percent, csq=csq, modem=self._modem_identity["model"],
            serving_cell="\n".join(cell["raw"] for cell in cells) or None, cells=cells,
            module_capabilities={**self._modem_identity, "gnss": "not_verified",
                                 "builtin_lbs": "not_verified", "external_lbs": "disabled",
                                 "queried_at": time.time()},
            source=self.config.modem_at_device,
        )

    def _poll_audio(self) -> None:
        configured_sink = shlex.quote(self.config.charger_speaker_sink)
        remote_probe = (
            f"configured={configured_sink}; "
            "if pactl get-sink-volume \"$configured\" >/dev/null 2>&1; then sink=$configured; "
            "else sink=$(pactl list short sinks | awk '$2 ~ /usb-/ {print $2; exit}'); fi; "
            "test -n \"$sink\"; "
            "pactl get-sink-volume \"$sink\"; pactl get-sink-mute \"$sink\"; echo __SINK__:$sink"
        )
        remote = self.runner(
            [
                "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                self.config.battery_ssh_host,
                remote_probe,
            ],
            5,
        )
        local_probe = (
            "card=$(awk '/USB-Audio/{print $1; exit}' /proc/asound/cards); "
            "test -n \"$card\"; "
            "controls=$(amixer -c \"$card\" scontrols); "
            "control=$(printf '%s\\n' \"$controls\" | sed -n \"s/^Simple mixer control '\\([^']*\\)'.*/\\1/p\" "
            "| grep -E '^(PCM|Playback Feature Unit)$' | head -n1); "
            "test -n \"$control\"; amixer -c \"$card\" sget \"$control\"; "
            "echo __CARD__:$card; echo __CONTROL__:$control"
        )
        local = self.runner(["bash", "-lc", local_probe], 4)
        remote_volume = re.search(r"/\s*(\d+)%\s*/", remote.stdout)
        local_volumes = re.findall(r"\[(\d+)%\]", local.stdout)
        remote_mute = re.search(r"Mute:\s*(yes|no)", remote.stdout)
        remote_sink = re.search(r"__SINK__:(\S+)", remote.stdout)
        local_card = re.search(r"__CARD__:(\S+)", local.stdout)
        local_control = re.search(r"__CONTROL__:(.+)", local.stdout)
        try:
            bluetooth_result = self.runner(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", self.audio_config.remote_host,
                 shlex.join(["python3", self.audio_config.bluetooth_helper, "--action", "status"])],
                8,
            )
            bluetooth = json.loads(bluetooth_result.stdout)
            if bluetooth_result.returncode or not isinstance(bluetooth, dict):
                raise ValueError("Bluetooth status is unavailable")
        except Exception as exc:
            bluetooth = {"available": False, "powered": False, "devices": [], "error": str(exc)}
        self.telemetry.on_audio(
            **bluetooth_audio_payload(bluetooth),
            speaker_3588={
                "online": bool(remote_volume),
                "volume_percent": int(remote_volume.group(1)) if remote_volume else None,
                "muted": bool(remote_mute and remote_mute.group(1) == "yes"),
                "device": "3588 Type-C USB Audio",
                "sink": remote_sink.group(1) if remote_sink else None,
            },
            speaker_nx={
                "online": bool(local_volumes),
                "volume_percent": int(local_volumes[0]) if local_volumes else None,
                "muted": "[off]" in local.stdout,
                "device": "NX USB Audio",
                "card": local_card.group(1) if local_card else None,
                "control": local_control.group(1).strip() if local_control else None,
            },
        )
