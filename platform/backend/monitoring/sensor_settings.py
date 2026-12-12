import math


def validate_sensor_parameters(value, kind):
    if not isinstance(value, dict):
        raise ValueError("parameters 必须是对象")
    booleans = {"enable_accel", "enable_gyro", "hold_back_imu_for_frames"}
    ranges = {
        "accel_fps": (0, 2000, True), "gyro_fps": (0, 2000, True),
        "linear_accel_cov": (0, float("inf"), False),
        "angular_velocity_cov": (0, float("inf"), False),
        "lidar_queue_size": (1, 10000, True), "imu_queue_size": (1, 10000, True),
    }
    choices = {"unite_imu_method": {0, 1, 2}, "qos_reliability": {0, 1}, "publish_freq": {5, 10, 20, 50}}
    allowed = (booleans | {"accel_fps", "gyro_fps", "unite_imu_method", "linear_accel_cov", "angular_velocity_cov"}
               if kind == "realsense" else {"publish_freq", "qos_reliability", "lidar_queue_size", "imu_queue_size"})
    for name, item in value.items():
        if name not in allowed:
            raise ValueError(f"不支持的参数：{name}")
        if name in booleans:
            if not isinstance(item, bool):
                raise ValueError(f"{name} 必须是布尔值")
            continue
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            raise ValueError(f"{name} 必须是有限数值")
        if name in choices and item not in choices[name]:
            raise ValueError(f"{name} 不在支持的选项中")
        if name in ranges:
            low, high, integer = ranges[name]
            if not low <= item <= high or (integer and int(item) != item):
                raise ValueError(f"{name} 超出允许范围")
    return dict(value)
