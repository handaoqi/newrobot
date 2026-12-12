"""Read RK3588 IMU configuration and service reports without opening the UART."""
import json
import math
from pathlib import Path
import re
import subprocess


def read_number(path):
    try:
        return float(Path(path).read_text().strip())
    except (OSError, ValueError):
        return None


def service_report(unit, rate_key):
    active = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=5).stdout.strip() == "active"
    log = subprocess.run(["journalctl", "-u", unit, "-n", "5", "--no-pager", "-o", "cat"], capture_output=True, text=True, timeout=5).stdout
    rates = re.findall(r"\b" + rate_key + r"=([\d.]+)", log)
    return {"service_active": active, "reported_hz": float(rates[-1]) if rates and active else None}


def probe():
    root = Path("/sys/bus/iio/devices")
    accel = root / "iio:device0"
    gyro = root / "iio:device2"
    accel_scale = read_number(accel / "in_accel_scale")
    gyro_scale = read_number(gyro / "in_anglvel_scale")
    gyro_range = None
    if gyro_scale:
        nominal = min([125, 250, 500, 1000, 2000], key=lambda value: abs(value - gyro_scale * 32768 * 180 / math.pi))
        if abs(nominal - gyro_scale * 32768 * 180 / math.pi) < nominal * 0.02:
            gyro_range = nominal
    return {
        "icm42688p": {"model": "ICM-42688-P", "identity_source": "factory_firmware_audit_20261124",
            "device": "/dev/ttyS1", "baud": 921600, "topic": "/imu/body", "source_topic": "attitude_data",
            "accel_range_g": None, "gyro_range_dps": None,
            "supported_accel_ranges_g": [2, 4, 8, 16],
            "supported_gyro_ranges_dps": [15.625, 31.25, 62.5, 125, 250, 500, 1000, 2000],
            "calibration_source": "MCU", "last_calibration_audit": "2026-11-24", "last_calibration_audit_valid": True,
            **service_report("roamerx-body-imu.service", "receive_hz")},
        "bmi088": {"model": "BMI088", "identity_source": "SPI3_IIO", "bus": "SPI3",
            "accel_device": "iio:device0", "gyro_device": "iio:device2",
            "accel_range_g": 6 if accel_scale and abs(accel_scale - 0.179443359) < 0.001 else None,
            "gyro_range_dps": gyro_range,
            "accel_odr_hz": read_number(accel / "in_accel_sampling_frequency"),
            "gyro_odr_hz": read_number(gyro / "in_anglvel_sampling_frequency"),
            **service_report("roamerx-bmi088.service", "mean_hz")},
    }


if __name__ == "__main__":
    print(json.dumps(probe()))
