import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from roamerx_edge.camera_control_adapter import CameraControlAdapter
from roamerx_edge.config import CameraControlConfig
from roamerx_edge.protocol import ProtocolError
from roamerx_edge.rk3588_camera_probe import parse_camera_parameters


def test_realsense_query_reads_metadata_without_restarting_streams():
    adapter = CameraControlAdapter(CameraControlConfig())
    events = []

    def run(command, **kwargs):
        if command[:3] == ["ros2", "param", "get"]:
            events.append("profile")
            return SimpleNamespace(returncode=0, stdout="String value is: 848x480x30", stderr="")
        events.append("enumerate")
        return SimpleNamespace(returncode=0, stdout="Depth 640x480 Z16 @ 15/30 Hz", stderr="")

    with patch("roamerx_edge.camera_control_adapter.subprocess.run", side_effect=run), patch(
        "roamerx_edge.camera_control_adapter.ros_parameters", return_value={
            "parameters": {"rgb_camera.color_profile": "848x480x30"}, "descriptors": {}, "available": True,
        }
    ), patch.object(
        adapter, "_systemctl", side_effect=lambda action, *args: events.append(action)
    ):
        result = adapter.realsense_capabilities()
    assert events == ["enumerate"]
    assert result["current"] == {"width": 848, "height": 480, "fps": 30}


def test_unavailable_realsense_does_not_report_a_fabricated_current_profile():
    adapter = CameraControlAdapter(CameraControlConfig())
    with patch("roamerx_edge.camera_control_adapter.subprocess.run", return_value=SimpleNamespace(
        returncode=1, stdout="", stderr="Node not found"
    )):
        assert adapter._current_realsense_profile() is None


def test_video_query_reports_the_measured_resolution_and_frame_rate():
    adapter = CameraControlAdapter(CameraControlConfig())
    output = json.dumps({"resolutions": [{"width": 1920, "height": 1080}], "fps": [30],
                         "current": {"width": 1920, "height": 1080, "fps": 30}, "query_source": "ssh_v4l2"})
    with patch("roamerx_edge.camera_control_adapter.subprocess.run", return_value=SimpleNamespace(
        returncode=0, stdout=output, stderr=""
    )) as run:
        assert adapter.camera_capabilities()["current"] == {"width": 1920, "height": 1080, "fps": 30}
    assert run.call_args.args[0][0] == "ssh"
    assert run.call_args.args[0][-2] == "3588"


def test_rkisp_reports_current_output_and_stepwise_range():
    result = parse_camera_parameters(
        "Format Video Capture Multiplanar:\n\tWidth/Height : 1920/1080\n\tPixel Format : 'NV12'",
        "[0]: 'NV12'\n Size: Stepwise 32x32 - 3840x2160 with step 8/8\n"
        "[1]: 'NV21'\n Size: Stepwise 32x32 - 3840x2160 with step 8/8",
        "Frames per second: 30.000 (300000/10000)", "/dev/video11", "/dev/v4l-subdev2",
    )
    assert result["current"] == {"width": 1920, "height": 1080, "fps": 30}
    assert result["pixel_format"] == "NV12"
    assert result["resolution_ranges"] == [{
        "min_width": 32, "min_height": 32, "max_width": 3840, "max_height": 2160,
        "step_width": 8, "step_height": 8,
    }]


def test_unknown_sensor_interval_is_reported_as_a_query_failure():
    with pytest.raises(ValueError, match="sensor frame interval"):
        parse_camera_parameters("Width/Height : 1920/1080", "", "unsupported ioctl", "video", "sensor")


def test_ssh_failure_does_not_return_fallback_capabilities():
    adapter = CameraControlAdapter(CameraControlConfig())
    with patch("roamerx_edge.camera_control_adapter.subprocess.run", return_value=SimpleNamespace(
        returncode=255, stdout="", stderr="SSH host unavailable"
    )), pytest.raises(ProtocolError, match="SSH host unavailable"):
        adapter.camera_capabilities()
