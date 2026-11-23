import json
from types import SimpleNamespace
from unittest.mock import patch

from roamerx_edge.camera_control_adapter import CameraControlAdapter
from roamerx_edge.config import CameraControlConfig


def test_realsense_reads_current_profile_before_restarting_for_enumeration():
    adapter = CameraControlAdapter(CameraControlConfig())
    events = []

    def run(command, **kwargs):
        if command[:3] == ["ros2", "param", "get"]:
            events.append("profile")
            return SimpleNamespace(returncode=0, stdout="String value is: 848x480x30", stderr="")
        events.append("enumerate")
        return SimpleNamespace(returncode=0, stdout="Depth 640x480 Z16 @ 15/30 Hz", stderr="")

    with patch("roamerx_edge.camera_control_adapter.subprocess.run", side_effect=run), patch.object(
        adapter, "_systemctl", side_effect=lambda action, *args: events.append(action)
    ):
        result = adapter.realsense_capabilities()
    assert events == ["profile", "stop", "enumerate", "start"]
    assert result["current"] == {"width": 848, "height": 480, "fps": 30}


def test_unavailable_realsense_does_not_report_a_fabricated_current_profile():
    adapter = CameraControlAdapter(CameraControlConfig())
    with patch("roamerx_edge.camera_control_adapter.subprocess.run", return_value=SimpleNamespace(
        returncode=1, stdout="", stderr="Node not found"
    )):
        assert adapter._current_realsense_profile() is None


def test_video_query_reports_the_measured_resolution_and_frame_rate():
    adapter = CameraControlAdapter(CameraControlConfig())
    output = json.dumps({"streams": [{"width": 1920, "height": 1080, "avg_frame_rate": "30000/1001"}]})
    with patch("roamerx_edge.camera_control_adapter.subprocess.run", return_value=SimpleNamespace(
        returncode=0, stdout=output, stderr=""
    )):
        assert adapter.camera_capabilities()["current"] == {"width": 1920, "height": 1080, "fps": 30}
