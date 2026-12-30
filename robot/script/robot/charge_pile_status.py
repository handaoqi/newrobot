#!/usr/bin/env python3
"""Read charge feedback without opening the UART or changing controller modes."""

import json
from pathlib import Path
import re
import subprocess
import time


MAX_FEEDBACK_AGE = 10.0
HELPER_MODES = {
    "dog_lying_down": "lying",
    "dog_status_unknown": "unknown",
    "dog_returning": "return",
}


def run(command, timeout=3):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                              check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def feedback_snapshot(owners, data_mode, unit, records, arc, boot_id, monotonic_now, wall_now):
    owner = owners[0] if len(owners) == 1 and data_mode else {}
    name = owner.get("name", "")
    legacy = (name in HELPER_MODES and unit.get("ActiveState") == "active"
              and bool(unit.get("InvocationID")))
    mode = "legacy" if legacy else "arc_platform" if name == "arc_platform" else "none"
    result = {
        "charger_controller_active": mode != "none",
        "charger_controller_mode": mode,
        "charger_backend": "legacy_helper" if legacy else mode,
        "legacy_charge_module": HELPER_MODES.get(name) if legacy else None,
        "arc_platform_active": mode == "arc_platform",
        "serial_owner": name,
        "dock_feedback_valid": False,
        "dock_feedback_age_seconds": None,
        "dock_feedback_source": mode if mode != "none" else None,
        "dock_feedback_sample_id": None,
        "dock_contact_confirmed": None,
        "bluetooth_connected": None,
        "charge_pin": None,
        "negative_contact": None,
        "positive_contact": None,
        "arc_dock_state": None,
        "arc_dock_error": "",
        "arc_dock_error_code": None,
        "arc_dock_contact": None,
    }
    if legacy:
        heartbeat = contact = None
        for record in records:
            if (record.get("_BOOT_ID") != boot_id
                    or record.get("_SYSTEMD_INVOCATION_ID") != unit["InvocationID"]
                    or str(record.get("_PID")) != str(owner["pid"])):
                continue
            try:
                stamp = int(record["__MONOTONIC_TIMESTAMP"]) / 1_000_000
            except (KeyError, TypeError, ValueError):
                continue
            age = monotonic_now - stamp
            if not 0 <= age <= MAX_FEEDBACK_AGE:
                continue
            message = record.get("MESSAGE", "")
            if not isinstance(message, str):
                continue
            match = re.search(r"^connected=(yes|no)$", message)
            if match and (heartbeat is None or stamp >= heartbeat[0]):
                heartbeat = (stamp, match[1] == "yes")
            match = re.search(r"charge pin=(\d+).*c-status=(\d+),c\+status=(\d+)", message)
            if match and (contact is None or stamp >= contact[0]):
                contact = (stamp, tuple(int(value) for value in match.groups()))
        if heartbeat:
            result["dock_feedback_valid"] = True
            result["bluetooth_connected"] = heartbeat[1]
            result["dock_feedback_age_seconds"] = round(monotonic_now - heartbeat[0], 3)
            if not heartbeat[1]:
                result.update(dock_feedback_valid=True, dock_contact_confirmed=False)
            elif contact:
                result.update(zip(("charge_pin", "negative_contact", "positive_contact"), contact[1]))
                result.update(dock_feedback_valid=True,
                              dock_contact_confirmed=all(value == 1 for value in contact[1]),
                              dock_feedback_age_seconds=round(monotonic_now - min(heartbeat[0], contact[0]), 3))
            result["dock_feedback_sample_id"] = (
                f"{boot_id}:{unit['InvocationID']}:{owner['pid']}:{heartbeat[0]}:"
                f"{contact[0] if contact else ''}"
            )
    elif mode == "arc_platform" and isinstance(arc, dict):
        stamp = arc.get("stamp") or {}
        try:
            age = wall_now - (int(stamp["sec"]) + int(stamp["nanosec"]) / 1_000_000_000)
            state = int(arc["state"])
            error_code = int(arc["error_code"])
        except (KeyError, TypeError, ValueError):
            return result
        if not 0 <= age <= MAX_FEEDBACK_AGE or state not in range(6):
            return result
        error = str(arc.get("error_msg") or "").strip()
        contact = state in {1, 2} and error_code == 0 and not error
        result.update(
            dock_feedback_valid=True,
            dock_feedback_age_seconds=round(age, 3),
            dock_feedback_sample_id=f"{boot_id}:{owner['pid']}:{stamp['sec']}:{stamp['nanosec']}",
            dock_contact_confirmed=contact,
            arc_dock_state=state,
            arc_dock_error=error,
            arc_dock_error_code=error_code,
            arc_dock_contact=contact,
        )
    return result


def collect():
    boot_id = read("/proc/sys/kernel/random/boot_id").replace("-", "")
    owners = []
    for pid in run(["lsof", "-t", "/dev/ttyUSB0"]).split():
        if not pid.isdigit():
            continue
        try:
            name = Path(f"/proc/{pid}/exe").resolve(strict=True).name
        except OSError:
            continue
        owners.append({"pid": int(pid), "name": name})
    unit = dict(line.split("=", 1) for line in run([
        "systemctl", "show", "roamerx-charge-pile.service",
        "-p", "ActiveState", "-p", "InvocationID",
    ]).splitlines() if "=" in line)
    records, arc = [], None
    if len(owners) == 1 and owners[0]["name"] in HELPER_MODES and unit.get("InvocationID"):
        output = run([
            "journalctl", "-u", "roamerx-charge-pile.service", "--no-pager", "-o", "json", "-n", "120",
            f"_BOOT_ID={boot_id}", f"_SYSTEMD_INVOCATION_ID={unit['InvocationID']}",
            f"_PID={owners[0]['pid']}",
            "--output-fields=MESSAGE,__MONOTONIC_TIMESTAMP,_BOOT_ID,_SYSTEMD_INVOCATION_ID,_PID",
        ])
        for line in output.splitlines():
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    elif len(owners) == 1 and owners[0]["name"] == "arc_platform":
        output = run([
            "bash", "-c", ". /opt/ros/humble/setup.bash; "
            "export ROS_DOMAIN_ID=24 RMW_IMPLEMENTATION=rmw_zenoh_cpp ROS_LOG_DIR=/tmp/roamerx_ros_logs; "
            "exec timeout 3 ros2 topic echo /arc/dock_state --once",
        ], timeout=4)
        try:
            import yaml
        except ImportError:
            pass
        else:
            try:
                arc = next((value for value in yaml.safe_load_all(output) if isinstance(value, dict)), None)
            except yaml.YAMLError:
                pass
    return feedback_snapshot(owners, read("/sys/class/gpio/gpio63/value") == "1", unit,
                             records, arc, boot_id, time.monotonic(), time.time())


if __name__ == "__main__":
    print(json.dumps(collect(), separators=(",", ":")))
