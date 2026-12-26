"""Lightweight ROS 2 sensor group health monitor for mapping UI."""

from __future__ import annotations

from collections import deque
import logging
import math
import threading
import time

LOGGER = logging.getLogger(__name__)


class SensorGroupMonitor:
    """Tracks live message rates and freshness for the 5 mapping sensor groups."""

    STALE_SECONDS = 2.5
    RATE_WINDOW_SECONDS = 2.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stamps: dict[str, deque[float]] = {
            "lidar": deque(maxlen=40),
            "lidar_imu": deque(maxlen=120),
            "odom": deque(maxlen=120),
            "tf": deque(maxlen=120),
            "rtk_fix": deque(maxlen=40),
            "rtk_ntrip": deque(maxlen=20),
            "bmi088": deque(maxlen=200),
            "rs_color": deque(maxlen=60),
            "rs_depth": deque(maxlen=60),
        }
        self._rtk_meta: dict = {}
        self._started = False
        self._thread: threading.Thread | None = None

    def ensure_started(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
        self._thread = threading.Thread(
            target=self._run,
            name="roamerx-sensor-group-monitor",
            daemon=True,
        )
        self._thread.start()

    def _record(self, key: str, msg=None) -> None:
        now = time.monotonic()
        with self._lock:
            self._stamps[key].append(now)
            if msg is not None and key == "rtk_fix":
                try:
                    st = int(msg.status.status)
                    cov0 = float(msg.position_covariance[0])
                    std_m = round(math.sqrt(cov0), 3) if cov0 >= 0.0 and math.isfinite(cov0) else None
                    has_ll = abs(float(msg.latitude)) > 1e-3 and abs(float(msg.longitude)) > 1e-3
                    self._rtk_meta["fix_status"] = st
                    self._rtk_meta["fix_std_m"] = std_m
                    self._rtk_meta["has_latlon"] = has_ll
                    self._rtk_meta["fix_mono"] = now
                except Exception:
                    pass
            elif msg is not None and key == "rtk_ntrip":
                try:
                    parsed = {}
                    for line in str(getattr(msg, "data", "") or "").splitlines():
                        if ":" in line:
                            k_s, v_s = line.split(":", 1)
                            parsed[k_s.strip()] = v_s.strip()
                    if "fusion_usable" in parsed:
                        self._rtk_meta["fusion_usable"] = parsed["fusion_usable"].lower() == "true"
                    if "horizontal_std_m" in parsed:
                        self._rtk_meta["ntrip_std_m"] = float(parsed["horizontal_std_m"])
                    for qk in ("quality", "ntrip_quality", "solution_status"):
                        if qk in parsed and parsed[qk]:
                            self._rtk_meta["ntrip_quality"] = parsed[qk].lower()
                            break
                except Exception:
                    pass

    def _run(self) -> None:
        try:
            import rclpy
            from rclpy.executors import SingleThreadedExecutor
            from rclpy.node import Node
            from rclpy.qos import qos_profile_sensor_data
            from nav_msgs.msg import Odometry
            from std_msgs.msg import String
            from sensor_msgs.msg import CameraInfo, Imu, NavSatFix, PointCloud2
            from tf2_msgs.msg import TFMessage
        except Exception as exc:
            LOGGER.warning("SensorGroupMonitor ROS 2 imports unavailable: %s", exc)
            return

        # Wait briefly for app.py to call rclpy.init()
        for _ in range(30):
            if rclpy.ok():
                break
            time.sleep(0.5)
        if not rclpy.ok():
            LOGGER.warning("SensorGroupMonitor skipped: rclpy context not initialized")
            return

        node = None
        executor = None
        try:
            node = Node("roamerx_sensor_group_monitor")
            subs = [
                ("/front_lidar", PointCloud2, "lidar"),
                ("/front_lidar/imu", Imu, "lidar_imu"),
                ("/odom/mc_odom", Odometry, "odom"),
                ("/tf", TFMessage, "tf"),
                ("/fix", NavSatFix, "rtk_fix"),
                ("/rtk/ntrip_status", String, "rtk_ntrip"),
                ("/imu/bmi088", Imu, "bmi088"),
                ("/camera/color/camera_info", CameraInfo, "rs_color"),
                ("/camera/depth/camera_info", CameraInfo, "rs_depth"),
            ]
            for topic, msg_type, key in subs:
                node.create_subscription(
                    msg_type,
                    topic,
                    lambda msg, k=key: self._record(k, msg),
                    qos_profile_sensor_data,
                )
            executor = SingleThreadedExecutor()
            executor.add_node(node)
            while rclpy.ok():
                executor.spin_once(timeout_sec=0.25)
        except Exception as exc:
            LOGGER.warning("SensorGroupMonitor loop stopped: %s", exc)
        finally:
            if executor is not None and node is not None:
                try:
                    executor.remove_node(node)
                except Exception:
                    pass
            if node is not None:
                try:
                    node.destroy_node()
                except Exception:
                    pass

    def _topic_stats(self, key: str, now: float) -> tuple[bool, float, float | None]:
        with self._lock:
            buf = list(self._stamps[key])
        if not buf:
            return False, 0.0, None
        age = max(0.0, now - buf[-1])
        online = age <= self.STALE_SECONDS
        recent = [t for t in buf if (now - t) <= self.RATE_WINDOW_SECONDS]
        if len(recent) >= 2:
            span = recent[-1] - recent[0]
            hz = (len(recent) - 1) / span if span > 0.05 else len(recent) / self.RATE_WINDOW_SECONDS
        elif recent:
            hz = 1.0 / self.RATE_WINDOW_SECONDS
        else:
            hz = 0.0
        return online, round(hz, 1), round(age, 2)

    def snapshot(self, origin: dict | None = None) -> dict:
        self.ensure_started()
        now = time.monotonic()

        lidar_ok, lidar_hz, lidar_age = self._topic_stats("lidar", now)
        limu_ok, limu_hz, limu_age = self._topic_stats("lidar_imu", now)
        odom_ok, odom_hz, odom_age = self._topic_stats("odom", now)
        tf_ok, tf_hz, tf_age = self._topic_stats("tf", now)
        fix_ok, fix_hz, fix_age = self._topic_stats("rtk_fix", now)
        bmi_ok, bmi_hz, bmi_age = self._topic_stats("bmi088", now)
        rsc_ok, rsc_hz, rsc_age = self._topic_stats("rs_color", now)
        rsd_ok, rsd_hz, rsd_age = self._topic_stats("rs_depth", now)

        # 1. MID360 LiDAR + built-in IMU
        if lidar_ok and limu_ok:
            lidar_entry = {
                "online": True,
                "frequency_hz": lidar_hz,
                "age_seconds": max(lidar_age or 0.0, limu_age or 0.0),
                "message": f"雷达 {lidar_hz:.1f} Hz · IMU {limu_hz:.0f} Hz",
            }
        elif lidar_ok or limu_ok:
            lidar_entry = {
                "online": False,
                "frequency_hz": lidar_hz if lidar_ok else limu_hz,
                "age_seconds": lidar_age if lidar_ok else limu_age,
                "message": "缺少内置 IMU" if lidar_ok else "缺少雷达点云",
            }
        else:
            lidar_entry = {"online": False, "frequency_hz": 0.0, "age_seconds": None, "message": "无雷达/IMU 数据"}

        # 2. Odometry / TF
        if odom_ok or tf_ok:
            parts = []
            if odom_ok:
                parts.append(f"里程计 {odom_hz:.0f} Hz")
            if tf_ok:
                parts.append(f"TF {tf_hz:.0f} Hz")
            odom_entry = {
                "online": True,
                "frequency_hz": odom_hz if odom_ok else tf_hz,
                "age_seconds": odom_age if odom_ok else tf_age,
                "message": " · ".join(parts),
            }
        else:
            odom_entry = {"online": False, "frequency_hz": 0.0, "age_seconds": None, "message": "无里程计/TF 数据"}

        # 3. RTK (merge origin monitor quality + /fix status + /rtk/ntrip_status)
        origin = origin or {}
        origin_age = origin.get("data_age_seconds")
        if origin_age is None:
            origin_age = origin.get("age_seconds")
        origin_fresh = origin_age is not None and float(origin_age) <= self.STALE_SECONDS
        with self._lock:
            rtk_meta = dict(self._rtk_meta)
        quality = str((origin.get("ntrip_quality") if origin_fresh else "") or rtk_meta.get("ntrip_quality") or "").lower()
        fix_status = rtk_meta.get("fix_status")
        has_ll = rtk_meta.get("has_latlon")
        std_m = origin.get("horizontal_std_m") if origin_fresh and origin.get("horizontal_std_m") is not None else rtk_meta.get("ntrip_std_m")
        if std_m is None:
            std_m = rtk_meta.get("fix_std_m")
        pos_fixed = bool(origin_fresh and origin.get("position_fixed")) or quality in ("rtk_fixed", "fixed") or fix_status == 2

        if pos_fixed:
            fix_state, usable, state_label = "fixed", True, "固定解(RTK FIX) · 可用"
        elif quality in ("rtk_float", "float") or fix_status == 1:
            fix_state, usable, state_label = "float", False, "浮点解(RTK FLOAT) · 暂不可用"
        elif quality == "standalone" or (fix_status == 0 and has_ll):
            fix_state, usable, state_label = "standalone", False, "单点解 · 不可用"
        elif fix_status == -1 or (has_ll is False):
            fix_state, usable, state_label = "no_fix", False, "无定位(NO_FIX) · 不可用"
        else:
            fix_state, usable, state_label = "unknown", False, "状态未知 · 待确认"

        if origin_fresh or fix_ok:
            parts = [state_label]
            if fix_ok and fix_hz > 0:
                parts.append(f"{fix_hz:.1f} Hz")
            if std_m is not None and float(std_m) < 50.0:
                parts.append(f"±{float(std_m):.2f}m")
            rtk_entry = {
                "online": True,
                "usable": usable,
                "fix_state": fix_state,
                "horizontal_std_m": round(float(std_m), 3) if std_m is not None else None,
                "frequency_hz": fix_hz,
                "age_seconds": fix_age if fix_ok else (round(float(origin_age), 2) if origin_age is not None else None),
                "message": " · ".join(parts),
            }
        else:
            rtk_entry = {"online": False, "usable": False, "fix_state": "offline", "frequency_hz": 0.0, "age_seconds": None, "message": "无 RTK 数据（室内可忽略）"}

        # 4. BMI088 external IMU
        if bmi_ok:
            bmi_entry = {
                "online": True,
                "frequency_hz": bmi_hz,
                "age_seconds": bmi_age,
                "message": f"在线 · {bmi_hz:.0f} Hz",
            }
        else:
            bmi_entry = {"online": False, "frequency_hz": 0.0, "age_seconds": None, "message": "未检测到数据"}

        # 5. RealSense D435i RGB-D
        if rsc_ok and rsd_ok:
            rs_entry = {
                "online": True,
                "frequency_hz": rsc_hz,
                "age_seconds": max(rsc_age or 0.0, rsd_age or 0.0),
                "message": f"彩色 {rsc_hz:.0f} Hz · 深度 {rsd_hz:.0f} Hz",
            }
        elif rsc_ok or rsd_ok:
            rs_entry = {
                "online": False,
                "frequency_hz": rsc_hz if rsc_ok else rsd_hz,
                "age_seconds": rsc_age if rsc_ok else rsd_age,
                "message": "仅彩色在线（缺深度）" if rsc_ok else "仅深度在线（缺彩色）",
            }
        else:
            rs_entry = {"online": False, "frequency_hz": 0.0, "age_seconds": None, "message": "未检测到图像流"}

        return {
            "lidar_imu": lidar_entry,
            "odom_tf": odom_entry,
            "rtk": rtk_entry,
            "bmi088": bmi_entry,
            "realsense": rs_entry,
        }
