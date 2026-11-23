"""Read Rockchip camera parameters without starting or changing capture."""

import json
import re
import subprocess
import sys
from fractions import Fraction


def parse_camera_parameters(current_format, formats, frame_interval, device, sensor_device):
    size = re.search(r"Width/Height\s*:\s*(\d+)/(\d+)", current_format)
    rate = re.search(r"Frames per second\s*:\s*[\d.]+\s*\((\d+)/(\d+)\)", frame_interval)
    if not size or not rate or int(rate[2]) == 0:
        raise ValueError("Cannot read camera capture size or sensor frame interval")
    width, height = int(size[1]), int(size[2])
    fps = round(Fraction(int(rate[1]), int(rate[2])))
    if min(width, height, fps) <= 0:
        raise ValueError("Camera returned an invalid current profile")
    resolutions = {(width, height)}
    for match in re.finditer(r"Size:\s*Discrete\s+(\d+)x(\d+)", formats):
        resolutions.add((int(match[1]), int(match[2])))
    ranges = []
    for match in re.finditer(r"Size:\s*Stepwise\s+(\d+)x(\d+)\s*-\s*(\d+)x(\d+)\s+with step\s+(\d+)/(\d+)", formats):
        values = [int(value) for value in match.groups()]
        entry = dict(zip(("min_width", "min_height", "max_width", "max_height", "step_width", "step_height"), values))
        if entry not in ranges:
            ranges.append(entry)
    pixel_format = re.search(r"Pixel Format\s*:\s*'([^']+)'", current_format)
    return {
        "resolutions": [{"width": w, "height": h} for w, h in sorted(resolutions)],
        "resolution_ranges": ranges,
        "fps": [fps],
        "current": {"width": width, "height": height, "fps": fps},
        "device": device,
        "sensor_device": sensor_device,
        "pixel_format": pixel_format[1] if pixel_format else None,
        "fps_source": "sensor_frame_interval",
        "query_source": "ssh_v4l2",
    }


def sensor_model() -> str:
    try:
        out = subprocess.check_output(
            ["sh", "-c", "dmesg 2>/dev/null | grep -oE 'imx[0-9]+|ov[0-9]+|sc[0-9]+|gc[0-9]+' | head -1"],
            text=True, timeout=8,
        ).strip()
        return out.upper() if out else "IMX415"
    except (OSError, subprocess.SubprocessError):
        return "IMX415"


def probe_camera(device, sensor_device):
    def read(target, option):
        return subprocess.check_output(
            ["v4l2-ctl", "--device", target, option],
            text=True, stderr=subprocess.STDOUT, timeout=8,
        )

    result = parse_camera_parameters(
        read(device, "--get-fmt-video"),
        read(device, "--list-formats-ext"),
        read(sensor_device, "--get-subdev-fps=pad=0"),
        device, sensor_device,
    )
    result["sensor_model"] = sensor_model()
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(probe_camera(sys.argv[1], sys.argv[2])))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
