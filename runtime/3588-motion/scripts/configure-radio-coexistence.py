#!/usr/bin/env python3
"""Move the MT7663 AP to a persistent, guarded 5 GHz/20 MHz profile."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import tempfile
import time


ROOT = Path("/home/firefly/dogrobot-runtime")
PROFILE = ROOT / "conf/radio-coexistence.json"
CHANNELS = (36, 40, 44, 48)


def parameters(country: str, channel: int) -> dict[str, str]:
    if not re.fullmatch(r"[A-Z]{2}", country) or country == "00":
        raise ValueError("An actual two-letter operating country is required")
    if channel not in CHANNELS:
        raise ValueError("Only non-DFS channels 36, 40, 44 and 48 are supported")
    return {
        "country_code": country, "hw_mode": "a", "channel": str(channel),
        "ieee80211d": "1", "ieee80211n": "1", "ieee80211ac": "1",
        "wmm_enabled": "1", "ht_capab": "[SHORT-GI-20]",
        "vht_oper_chwidth": "0", "vht_oper_centr_freq_seg0_idx": "0",
        "vht_oper_centr_freq_seg1_idx": "0",
    }


def render_config(original: str, country: str, channel: int) -> str:
    updates = parameters(country, channel)
    seen = set()
    lines = []
    for line in original.splitlines():
        stripped = line.strip()
        key, separator, _value = stripped.partition("=")
        key = key.strip()
        if not stripped.startswith("#") and separator and key == "bss":
            raise ValueError("This tool requires a single-BSS hostapd configuration")
        if not stripped.startswith("#") and separator and key in updates:
            if key in seen:
                raise ValueError(f"Duplicate hostapd parameter: {key}")
            seen.add(key)
            lines.append(f"{key}={updates[key]}")
        else:
            lines.append(line)
    lines.extend(f"{key}={value}" for key, value in updates.items() if key not in seen)
    return "\n".join(lines) + "\n"


def atomic_write(path: Path, body: bytes) -> None:
    metadata = path.stat() if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".roamerx-radio-", delete=False) as output:
        temporary = Path(output.name)
        try:
            os.fchmod(output.fileno(), stat.S_IMODE(metadata.st_mode) if metadata else 0o600)
            if metadata:
                os.fchown(output.fileno(), metadata.st_uid, metadata.st_gid)
            output.write(body)
            output.flush()
            os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def ap_status() -> dict[str, str]:
    result = subprocess.run(
        ["hostapd_cli", "-i", "ap0", "status"], capture_output=True, text=True, timeout=5,
    )
    if result.returncode:
        return {}
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def restart_hostapd() -> None:
    subprocess.run(["systemctl", "restart", "hostapd.service"], check=True, timeout=25)


def interrupted(signum, _frame):
    raise InterruptedError(f"AP configuration interrupted by signal {signum}")


def wait_for_ap(channel: int, require_client: bool, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = ap_status()
        if (status.get("state") == "ENABLED" and status.get("freq") == str(5000 + channel * 5)
                and (not require_client or int(status.get("num_sta[0]", "0")) > 0)):
            return status
        time.sleep(1)
    raise RuntimeError("5 GHz AP or client rejoin was not confirmed before the deadline")


def apply_configuration(config: Path, profile: Path, backups: Path,
                        country: str, channel: int, timeout: float = 60) -> dict:
    original = config.read_bytes()
    updated = render_config(original.decode("utf-8"), country, channel).encode("utf-8")
    previous_profile = profile.read_bytes() if profile.exists() else None
    before = ap_status()
    require_client = int(before.get("num_sta[0]", "0")) > 0
    backup = backups / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + f"-{time.time_ns()}")
    backup.mkdir(parents=True, mode=0o700)
    atomic_write(backup / "hostapd.conf", original)
    if previous_profile is not None:
        atomic_write(backup / "radio-coexistence.json", previous_profile)
    try:
        atomic_write(profile, json.dumps({"country": country, "channel": channel, "width_mhz": 20}).encode())
        atomic_write(config, updated)
        restart_hostapd()
        after = wait_for_ap(channel, require_client, timeout)
    except Exception:
        if previous_profile is None:
            profile.unlink(missing_ok=True)
        else:
            atomic_write(profile, previous_profile)
        atomic_write(config, original)
        restart_hostapd()
        raise
    return {"applied": True, "country": country, "channel": channel, "frequency_mhz": after["freq"],
            "width_mhz": 20, "clients": int(after.get("num_sta[0]", "0")), "backup": str(backup)}


@contextmanager
def quiesce_ap_watchdog():
    # Its GPIO reset affects both radios; a planned hostapd restart is not a radio fault.
    paused = []
    try:
        for process in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                arguments = process.read_bytes().split(b"\0")
                if b"/usr/local/bin/robot_ap_run.sh" in arguments:
                    pid = int(process.parent.name)
                    os.kill(pid, signal.SIGSTOP)
                    paused.append(pid)
            except (ProcessLookupError, FileNotFoundError, PermissionError):
                continue
        yield
    finally:
        for pid in paused:
            try:
                os.kill(pid, signal.SIGCONT)
            except ProcessLookupError:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true")
    action.add_argument("--prepare", action="store_true", help="Apply the saved profile before hostapd starts")
    parser.add_argument("--country")
    parser.add_argument("--channel", type=int, default=36, choices=CHANNELS)
    parser.add_argument("--config", type=Path, default=Path("/etc/hostapd/hostapd.conf"))
    parser.add_argument("--profile", type=Path, default=PROFILE)
    parser.add_argument("--rejoin-timeout", type=float, default=60)
    args = parser.parse_args()
    if args.prepare:
        if not args.profile.exists():
            return
        saved = json.loads(args.profile.read_text())
        updated = render_config(args.config.read_text(), str(saved["country"]), int(saved["channel"]))
        if updated != args.config.read_text():
            atomic_write(args.config, updated.encode("utf-8"))
        return
    if not args.country:
        parser.error("--country is required; it must match the actual operating location")
    updates = parameters(args.country, args.channel)
    render_config(args.config.read_text(), args.country, args.channel)
    if not args.apply:
        print(json.dumps({"apply": False, "parameters": updates}))
        return
    if os.geteuid() != 0:
        parser.error("--apply requires root")
    if not 5 <= args.rejoin_timeout <= 90:
        parser.error("--rejoin-timeout must be between 5 and 90 seconds")
    if Path("/sys/class/net/eth0/carrier").read_text().strip() != "1":
        raise RuntimeError("The wired management link eth0 must be connected")
    with Path("/run/lock/roamerx-radio-coexistence.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        handlers = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            with quiesce_ap_watchdog():
                result = apply_configuration(args.config, args.profile, ROOT / "data/radio-coexistence/backups",
                                             args.country, args.channel, args.rejoin_timeout)
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
