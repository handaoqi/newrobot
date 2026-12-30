"""Read-only long-running verification of the live cellular refresh policy."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import time


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def audit_checks(attempts):
    issues, daily, handovers = [], 0, 0
    observed_handovers = set()
    rows = sorted((row for row in attempts if finite(row.get("lookup_at"))), key=lambda row: row["lookup_at"])
    for index, row in enumerate(rows):
        when = row["lookup_at"]
        minimum = max(600, row.get("minimum_interval_seconds", 600))
        if index and when - rows[index-1]["lookup_at"] < minimum - .01:
            issues.append({"code": "global_interval", "lookup_at": when})
        previous = row.get("previous_lookup_at")
        if (row.get("reason") == "same_cell_daily" and row.get("previous_status") == "valid"
                and finite(previous)):
            if when - previous < max(86400, row.get("daily_interval_seconds", 86400)) - .01:
                issues.append({"code": "same_cell_early", "lookup_at": when})
            elif row.get("status") == "valid":
                daily += 1
        pending = row.get("pending_since")
        if row.get("reason") == "cell_changed" and finite(pending):
            if pending not in observed_handovers and when - pending > 600.01:
                issues.append({"code": "handover_late", "lookup_at": when})
            elif when - pending <= 600.01 and row.get("status") == "valid":
                handovers += 1
            observed_handovers.add(pending)
    return {"violations": issues, "daily_refreshes_verified": daily,
            "handover_refreshes_verified": handovers, "attempts_observed": len(rows)}


def load_attempts(database):
    with sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True, timeout=1) as connection:
        row = connection.execute("SELECT value FROM agent_metadata WHERE key=?", ("geo_location.cellular.v2",)).fetchone()
    value = json.loads(row[0]) if row else {}
    return value.get("audit", []) if isinstance(value, dict) else []


class AcceptanceObservation:
    def __init__(self, started_at, duration_seconds=90000, saved=None):
        self.data = saved or {"started_at": started_at, "deadline": started_at + duration_seconds,
                             "samples": 0, "fresh_samples": 0, "max_gap_seconds": 0,
                             "observed_cell_changes": 0, "attempts": []}

    def observe(self, snapshot, attempts, now):
        data = self.data
        if now < data.get("observed_until", data["started_at"]) - .01:
            data["clock_discontinuity"] = True
        data["samples"] += 1
        sampled = snapshot.get("sampled_at") if isinstance(snapshot, dict) else None
        if finite(sampled) and -1 <= now - sampled <= 5:
            gap = now-data.get("last_fresh_at", data["started_at"])
            data["max_gap_seconds"] = max(data["max_gap_seconds"], gap)
            if gap > 30 or "continuous_since" not in data:
                data["continuous_since"] = now
            data["last_fresh_at"] = now
            data["fresh_samples"] += 1
            cellular = (snapshot.get("sources") or {}).get("cellular") or {}
            identity = cellular.get("cell_identity")
            if identity and data.get("last_cell_identity") and identity != data["last_cell_identity"]:
                data["observed_cell_changes"] += 1
            if identity:
                data["last_cell_identity"] = identity
            data["inertial_status"] = (snapshot.get("inertial") or {}).get("status")
        known = {row["lookup_at"]: row for row in data["attempts"]}
        for row in attempts:
            if finite(row.get("lookup_at")) and row["lookup_at"] >= data["started_at"]:
                known[row["lookup_at"]] = {key: row.get(key) for key in (
                    "lookup_at", "provider", "cell_identity", "reason", "pending_since", "previous_lookup_at",
                    "previous_status", "minimum_interval_seconds", "daily_interval_seconds", "status", "elapsed_seconds")}
        data["attempts"] = sorted(known.values(), key=lambda row: row["lookup_at"])[-256:]
        data["observed_until"] = now
        data["elapsed_seconds"] = max(0, now-data["started_at"])
        checks = audit_checks(data["attempts"])
        checks["continuous_day_verified"] = bool(now-data.get("continuous_since", now) >= 86400
            and data["fresh_samples"] > 1 and now-data.get("last_fresh_at", 0) <= 30
            and not data.get("clock_discontinuity"))
        data["checks"] = checks
        data["status"] = "failed" if checks["violations"] else "running" if now < data["deadline"] else (
            "passed" if checks["continuous_day_verified"] and checks["daily_refreshes_verified"]
            and checks["handover_refreshes_verified"] else "incomplete")
        return data


def save_report(path, report):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(report, stream, ensure_ascii=True, indent=2)
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", default="/home/dogrobot/runtime/nx-edge/data/edge-agent")
    parser.add_argument("--report", default="/home/dogrobot/runtime/nx-edge/data/geo-acceptance/report.json")
    parser.add_argument("--hours", type=float, default=25)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not 0 < args.hours <= 168:
        parser.error("hours must be greater than zero and at most 168")
    directory, target = Path(args.directory), Path(args.report)
    saved = json.loads(target.read_text()) if target.exists() else None
    observation = AcceptanceObservation(time.time(), args.hours*3600, saved)
    while True:
        try:
            snapshot = json.loads((directory / "geo-location.json").read_text())
            attempts = load_attempts(directory / "edge.db")
            observation.data.pop("read_error", None)
        except (OSError, ValueError, sqlite3.Error):
            snapshot, attempts = {}, []
            observation.data["read_error"] = "snapshot_or_audit_unavailable"
        report = observation.observe(snapshot, attempts, time.time())
        report["updated_at"] = datetime.now(timezone.utc).isoformat()
        save_report(target, report)
        if args.once or time.time() >= report["deadline"]:
            break
        time.sleep(10)


if __name__ == "__main__":
    main()
