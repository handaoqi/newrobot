"""Write recording_manifest.yaml from a rosbag2 session directory."""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

import yaml

LOGGER = logging.getLogger(__name__)

REQUIRED_TOPICS = (
    "/front_lidar",
    "/front_lidar/imu",
    "/fix",
    "/rtk_pvh",
    "/rtk/ntrip_status",
    "/navigation/clock_mapping",
    "/odom/localization_odom",
    "/slam_odom",
    "/tf",
    "/tf_static",
    "/imu/bmi088",
    "/imu/body/inertial_input",
    "/odom/body_imu_ins",
    "/camera/color/image_raw",
    "/camera/color/camera_info",
    "/camera/depth/image_rect_raw",
    "/camera/depth/camera_info",
    "/camera/infra1/image_rect_raw",
    "/camera/infra1/camera_info",
    "/camera/infra2/image_rect_raw",
    "/camera/infra2/camera_info",
    "/camera/aligned_depth_to_color/image_raw",
    "/camera/aligned_depth_to_color/camera_info",
    "/camera/depth/color/points",
    "/camera/extrinsics/depth_to_color",
    "/uni_heading",
    "/uni_best_nav",
)

REQUIRED_TOPIC_GROUPS = {
    "body_imu_raw": ("/imu/body",),
}


def write_recording_manifest(bag_dir: str | Path, output_path: str | Path | None = None) -> dict[str, Any]:
    bag = Path(bag_dir)
    metadata_path = bag / "metadata.yaml"
    if not metadata_path.is_file():
        raise FileNotFoundError(f"rosbag metadata.yaml not found: {metadata_path}")
    raw = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
    info = raw.get("rosbag2_bagfile_information") or raw
    topics = []
    missing = []
    present = set()
    nonempty = set()
    for entry in info.get("topics_with_message_count") or []:
        metadata = entry.get("topic_metadata") or {}
        name = str(metadata.get("name") or "")
        present.add(name)
        if int(entry.get("message_count") or 0) > 0:
            nonempty.add(name)
        topics.append(
            {
                "name": name,
                "type": str(metadata.get("type") or ""),
                "serialization_format": str(metadata.get("serialization_format") or ""),
                "message_count": int(entry.get("message_count") or 0),
                "offered_qos_profiles": metadata.get("offered_qos_profiles") or [],
            }
        )
    for name in REQUIRED_TOPICS:
        if name not in nonempty:
            missing.append(name)
    starting_ns = int(((info.get("starting_time") or {}).get("nanoseconds_since_epoch")) or 0)
    duration_ns = int(((info.get("duration") or {}).get("nanoseconds")) or 0)
    start_unix = starting_ns / 1e9 if starting_ns else 0.0
    end_unix = start_unix + (duration_ns / 1e9 if duration_ns else 0.0)
    system_now = time.time()
    duration_seconds = duration_ns / 1e9
    for topic in topics:
        topic["session_average_hz"] = (
            topic["message_count"] / duration_seconds if duration_seconds > 0 else None
        )
    missing_groups = [
        name for name, alternatives in REQUIRED_TOPIC_GROUPS.items()
        if not any(topic in nonempty for topic in alternatives)
    ]
    manifest = {
        "schema_version": 1,
        "bag_dir": str(bag),
        "storage_identifier": str(info.get("storage_identifier") or ""),
        "topics": topics,
        "required_topics": list(REQUIRED_TOPICS),
        "missing_required_topics": missing,
        "zero_message_topics": sorted(present - nonempty),
        "missing_sensor_groups": missing_groups,
        "sensor_coverage_complete": not missing and not missing_groups,
        "drop_detection": "unknown_not_measured",
        "start_time_unix": start_unix,
        "end_time_unix": end_unix,
        "duration_seconds": duration_ns / 1e9 if duration_ns else 0.0,
        "message_count": int(info.get("message_count") or sum(item["message_count"] for item in topics)),
        "dropped_messages": None,
        "ros_to_system_time_offset_seconds": None,
        "report_delay_seconds": (system_now - end_unix) if end_unix else None,
        # Receipt timestamps show availability, not position/heading quality.
        "rtk_observed_intervals": _rtk_valid_intervals(bag, info),
        "rtk_valid_intervals": [],
        "rtk_quality_validation": "not_performed",
    }
    destination = Path(output_path) if output_path else bag / "recording_manifest.yaml"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return manifest


def _rtk_valid_intervals(bag: Path, info: dict) -> list[dict]:
    """Timestamps of every /fix message in the bag, whatever the storage format.

    Bags recorded before the mcap switch are sqlite3 and keep the direct .db3
    query below: it needs no ROS runtime and is what the existing bags on disk
    were validated against. Anything else goes through rosbag2_py, which reads
    the plugin out of metadata.yaml.
    """
    if str(info.get("storage_identifier") or "sqlite3") != "sqlite3":
        return _rtk_valid_intervals_rosbag2(bag)
    db_files = [bag / name for name in (info.get("relative_file_paths") or []) if str(name).endswith(".db3")]
    if not db_files:
        db_files = list(bag.glob("*.db3"))
    if not db_files:
        return []
    try:
        connection = sqlite3.connect(f"file:{db_files[0]}?mode=ro", uri=True)
    except sqlite3.Error:
        return []
    try:
        row = connection.execute("SELECT id FROM topics WHERE name = '/fix'").fetchone()
        if not row:
            return []
        stamps = [
            int(stamp) / 1e9
            for (stamp,) in connection.execute(
                "SELECT timestamp FROM messages WHERE topic_id = ? ORDER BY timestamp",
                (row[0],),
            )
        ]
    except sqlite3.Error:
        return []
    finally:
        connection.close()
    return _intervals_from_stamps(stamps)


def _rtk_valid_intervals_rosbag2(bag: Path) -> list[dict]:
    # Imported lazily: scripts/test_agents.sh runs on a bare python3 and this
    # module must stay importable without a ROS environment. Every failure
    # degrades to "no intervals", matching what the sqlite3 path already does.
    try:
        import rosbag2_py
    except ImportError:
        LOGGER.warning("rosbag2_py unavailable; skipping RTK intervals for %s", bag)
        return []
    reader = rosbag2_py.SequentialReader()
    try:
        # An empty storage_id makes rosbag2 pick the plugin named in
        # metadata.yaml, so this one call covers mcap and sqlite3 alike.
        reader.open(
            rosbag2_py.StorageOptions(uri=str(bag), storage_id=""),
            rosbag2_py.ConverterOptions("cdr", "cdr"),
        )
        reader.set_filter(rosbag2_py.StorageFilter(topics=["/fix"]))
        stamps = []
        while reader.has_next():
            _topic, _data, stamp_ns = reader.read_next()
            stamps.append(int(stamp_ns) / 1e9)
    except Exception as exc:  # noqa: BLE001 - storage plugins raise RuntimeError
        LOGGER.warning("could not read /fix timestamps from %s: %s", bag, exc)
        return []
    finally:
        del reader
    stamps.sort()
    return _intervals_from_stamps(stamps)


def _intervals_from_stamps(stamps: list[float]) -> list[dict]:
    if not stamps:
        return []
    return [{"start_unix": stamps[0], "end_unix": stamps[-1], "sample_count": len(stamps), "source": "bag_fix_timestamps"}]


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bag_dir")
    args = parser.parse_args()
    report = write_recording_manifest(args.bag_dir)
    print(json.dumps({key: report[key] for key in (
        "sensor_coverage_complete", "missing_required_topics", "missing_sensor_groups",
        "zero_message_topics", "message_count", "duration_seconds",
    )}))
