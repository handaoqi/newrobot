import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_sensor_recording_scripts_parse():
    scripts = ROOT / "robot" / "script" / "robot"
    for name in ("mapping_rosbag.sh", "ensure_mapping_sensors.sh"):
        subprocess.run(["bash", "-n", str(scripts / name)], check=True)


def test_discovery_excludes_redundant_transports_not_raw_images():
    script = (ROOT / "robot/script/robot/mapping_rosbag.sh").read_text()
    assert 'ROSBAG_RECORD_ALL="${ROSBAG_RECORD_ALL:-1}"' in script
    assert "selection_args=(--regex" in script
    assert "/(compressed|compressedDepth|theora)(/|$)|/_action/" in script
    assert "selection_args+=(--regex" not in script
    assert "--no-discovery" not in script
    assert "shutil.disk_usage(bag_dir).free" in script


def test_raw_body_and_fallback_are_required_separately():
    script = (ROOT / "robot/script/robot/ensure_mapping_sensors.sh").read_text()
    assert 'wait_for_message /imu/body "3588 body IMU"' in script
    assert "wait_for_message /imu/bmi088 BMI088" in script
