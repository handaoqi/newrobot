from types import SimpleNamespace

import yaml

from roamerx_edge.config import MappingConfig
from roamerx_edge.mapping_adapter import MappingAdapter
from roamerx_edge import mapping_cli
from roamerx_edge.recording_manifest import (
    REQUIRED_TOPICS, REQUIRED_TOPIC_GROUPS, write_recording_manifest,
)


def test_mapping_defaults_to_recording_and_explicit_opt_out(monkeypatch, tmp_path):
    adapter = MappingAdapter(MappingConfig(map_dir=str(tmp_path)), SimpleNamespace(robot_id="test"))
    calls = []
    monkeypatch.setattr(adapter, "_rosbag_status", lambda: {"running": False})
    monkeypatch.setattr(adapter, "_start_rosbag", lambda label: calls.append(label))
    monkeypatch.setattr(adapter, "_stop_rosbag", lambda: calls.append("stop"))
    adapter._configure_mapping_recording({}, "default")
    assert calls == ["default"]
    adapter._configure_mapping_recording({"record_rosbag": False}, "disabled")
    adapter._configure_mapping_recording({}, "still-disabled")
    assert calls == ["default", "stop"]


def test_cli_records_by_default_and_supports_explicit_opt_out(monkeypatch):
    seen = []
    monkeypatch.setattr(mapping_cli, "build_adapter", lambda _: SimpleNamespace(
        save_mapping=lambda command: seen.append(command) or {"state": "exited"},
    ))
    assert mapping_cli.main(["save", "--config", "/dev/null"]) == 0
    assert seen[-1]["record_rosbag"] is True
    assert mapping_cli.main(["save", "--config", "/dev/null", "--no-record-rosbag"]) == 0
    assert seen[-1]["record_rosbag"] is False


def _metadata(tmp_path, zero_topic=None):
    names = set(REQUIRED_TOPICS)
    for alternatives in REQUIRED_TOPIC_GROUPS.values():
        names.add(alternatives[0])
    entries = [{"topic_metadata": {"name": name, "type": "sensor_msgs/msg/Imu"},
                "message_count": 0 if name == zero_topic else 20} for name in names]
    payload = {"rosbag2_bagfile_information": {
        "storage_identifier": "sqlite3", "starting_time": {"nanoseconds_since_epoch": 1000000000},
        "duration": {"nanoseconds": 2000000000}, "topics_with_message_count": entries,
    }}
    (tmp_path / "metadata.yaml").write_text(yaml.safe_dump(payload))


def test_all_sensor_coverage_reports_session_average_rates(tmp_path):
    _metadata(tmp_path)
    report = write_recording_manifest(tmp_path)
    assert report["sensor_coverage_complete"] is True
    assert report["missing_sensor_groups"] == []
    assert all(topic["session_average_hz"] == 10 for topic in report["topics"])
    assert report["drop_detection"] == "unknown_not_measured"
    assert report["dropped_messages"] is None
    assert report["ros_to_system_time_offset_seconds"] is None
    assert report["rtk_valid_intervals"] == []
    assert report["rtk_quality_validation"] == "not_performed"


def test_zero_message_sensor_is_missing_not_healthy(tmp_path):
    _metadata(tmp_path, "/camera/depth/image_rect_raw")
    report = write_recording_manifest(tmp_path)
    assert report["sensor_coverage_complete"] is False
    assert "/camera/depth/image_rect_raw" in report["missing_required_topics"]
    assert report["zero_message_topics"] == ["/camera/depth/image_rect_raw"]


def test_body_imu_raw_is_not_substituted_by_filtered_or_lidar_imu(tmp_path):
    _metadata(tmp_path, "/imu/body")
    report = write_recording_manifest(tmp_path)
    assert report["missing_sensor_groups"] == ["body_imu_raw"]
    assert report["sensor_coverage_complete"] is False


def test_cross_board_clock_mapping_is_required_for_replay(tmp_path):
    _metadata(tmp_path, "/navigation/clock_mapping")
    report = write_recording_manifest(tmp_path)
    assert report["sensor_coverage_complete"] is False
    assert "/navigation/clock_mapping" in report["missing_required_topics"]
