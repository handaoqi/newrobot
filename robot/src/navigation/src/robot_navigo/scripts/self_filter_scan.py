#!/usr/bin/env python3
"""Filter fixed robot-body reflections from a base_link LaserScan."""

from __future__ import annotations

import math
import json
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import LaserScan
from std_msgs.msg import Bool, String
from rclpy.qos import DurabilityPolicy, QoSProfile


def scan_end_stamp(
    seconds: int, nanoseconds: int, scan_time_seconds: float
) -> tuple[int, int]:
    """Return a normalized timestamp at the end of a completed scan frame."""
    offset_nanoseconds = max(0, round(float(scan_time_seconds) * 1_000_000_000))
    total_nanoseconds = int(seconds) * 1_000_000_000 + int(nanoseconds)
    total_nanoseconds += offset_nanoseconds
    return divmod(total_nanoseconds, 1_000_000_000)


class SelfFilterScan(Node):
    """Remove only the calibrated chassis/foreleg reflection rectangle."""

    def __init__(self) -> None:
        super().__init__("self_filter_scan")
        self.declare_parameter("self_x_min", 0.10)
        self.declare_parameter("self_x_max", 0.46)
        self.declare_parameter("self_y_min", -0.19)
        self.declare_parameter("self_y_max", 0.10)
        self.declare_parameter("stamp_at_scan_end", True)
        self.declare_parameter("performance_log_interval_seconds", 10.0)
        self._x_min = float(self.get_parameter("self_x_min").value)
        self._x_max = float(self.get_parameter("self_x_max").value)
        self._y_min = float(self.get_parameter("self_y_min").value)
        self._y_max = float(self.get_parameter("self_y_max").value)
        self._stamp_at_scan_end = bool(
            self.get_parameter("stamp_at_scan_end").value
        )
        self._performance_log_interval = max(
            1.0, float(self.get_parameter("performance_log_interval_seconds").value)
        )
        self._angle_key: tuple[int, float, float] | None = None
        self._cosines: list[float] = []
        self._sines: list[float] = []
        self._window_started_at = time.perf_counter()
        self._window_scans = 0
        self._window_filtered_points = 0
        self._window_processing_seconds = 0.0
        self._publisher = self.create_publisher(
            LaserScan, "scan_out", qos_profile_sensor_data
        )
        self.create_subscription(
            LaserScan, "scan_in", self._on_scan, qos_profile_sensor_data
        )
        self._warned_frame = False
        self._automatic = False
        self._clock_mapping = {}
        self.create_subscription(Bool, '/navigation/automatic_active',
            lambda message: setattr(self, '_automatic', message.data),
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.create_subscription(String, '/navigation/clock_mapping', self._on_clock_mapping, 10)
        self.get_logger().info(
            f"self filter active: {self._x_min:.2f}<=x<={self._x_max:.2f}, "
            f"{self._y_min:.2f}<=y<={self._y_max:.2f} in base_link, "
            f"stamp_at_scan_end={self._stamp_at_scan_end}"
        )

    def _on_clock_mapping(self, message):
        try:
            self._clock_mapping = json.loads(message.data)
        except (ValueError, TypeError):
            self._clock_mapping = {}

    def _on_scan(self, scan: LaserScan) -> None:
        processing_started_at = time.perf_counter()
        if scan.header.frame_id != "base_link":
            if self._automatic:
                return
            if not self._warned_frame:
                self.get_logger().warning(
                    "expected base_link scan, received %s; self filtering disabled",
                    scan.header.frame_id,
                )
                self._warned_frame = True
            self._publisher.publish(scan)
            return

        angle_key = (len(scan.ranges), scan.angle_min, scan.angle_increment)
        if angle_key != self._angle_key:
            self._angle_key = angle_key
            self._cosines = [
                math.cos(scan.angle_min + index * scan.angle_increment)
                for index in range(len(scan.ranges))
            ]
            self._sines = [
                math.sin(scan.angle_min + index * scan.angle_increment)
                for index in range(len(scan.ranges))
            ]

        filtered = LaserScan()
        filtered.header.frame_id = scan.header.frame_id
        filtered.header.stamp = scan.header.stamp
        if self._automatic:
            mapping = self._clock_mapping
            try:
                if (mapping.get('valid') is not True or not 0 <= mapping['error'] <= .005
                        or not 0 <= time.time()-mapping['updated'] <= 5):
                    return
                stamp = scan.header.stamp.sec+scan.header.stamp.nanosec*1e-9+mapping['offsets']['rk_tai']
                if not -.005 <= time.time()-stamp <= .3:
                    return
                filtered.header.stamp.sec, filtered.header.stamp.nanosec = divmod(round(stamp*1e9), 10**9)
            except (KeyError, TypeError, ValueError):
                return
        if self._stamp_at_scan_end and scan.scan_time > 0.0:
            seconds, nanoseconds = scan_end_stamp(
                filtered.header.stamp.sec,
                filtered.header.stamp.nanosec,
                scan.scan_time,
            )
            filtered.header.stamp.sec = seconds
            filtered.header.stamp.nanosec = nanoseconds
        filtered.angle_min = scan.angle_min
        filtered.angle_max = scan.angle_max
        filtered.angle_increment = scan.angle_increment
        filtered.time_increment = scan.time_increment
        filtered.scan_time = scan.scan_time
        filtered.range_min = scan.range_min
        filtered.range_max = scan.range_max
        filtered.ranges = list(scan.ranges)
        filtered.intensities = list(scan.intensities)

        filtered_points = 0
        for index, distance in enumerate(filtered.ranges):
            if not math.isfinite(distance):
                continue
            x = distance * self._cosines[index]
            y = distance * self._sines[index]
            if self._x_min <= x <= self._x_max and self._y_min <= y <= self._y_max:
                filtered.ranges[index] = math.inf
                filtered_points += 1
        self._publisher.publish(filtered)
        self._window_scans += 1
        self._window_filtered_points += filtered_points
        self._window_processing_seconds += time.perf_counter() - processing_started_at
        now = time.perf_counter()
        elapsed = now - self._window_started_at
        if elapsed >= self._performance_log_interval:
            self.get_logger().info(
                "self filter perf scans=%d rate=%.2fHz avg_ms=%.3f filtered_points=%d"
                % (
                    self._window_scans,
                    self._window_scans / elapsed,
                    1000.0 * self._window_processing_seconds / max(self._window_scans, 1),
                    self._window_filtered_points,
                )
            )
            self._window_started_at = now
            self._window_scans = 0
            self._window_filtered_points = 0
            self._window_processing_seconds = 0.0


def main() -> None:
    rclpy.init()
    node = SelfFilterScan()
    try:
        rclpy.spin(node)
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
