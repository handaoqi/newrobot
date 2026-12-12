# RK3588 BMI088 ROS2 Publisher

The SPI3 BMI088 publishes `sensor_msgs/msg/Imu` on `/imu/bmi088` at 800 Hz:

- Accelerometer: 6g range, 800 Hz native ODR.
- Gyroscope: 1000 Hz native ODR; existing range retained (currently 500 dps).
- ROS2: domain 24, `rmw_zenoh_cpp`, sensor-data QoS, frame `bmi088_link`.
- Acceleration is in m/s^2 including gravity, angular velocity in rad/s.
- Native chip axes are preserved. There is no new base-frame TF or fusion.
- Orientation is unavailable (`orientation_covariance[0] = -1`).

BMI088 does not support 1000 Hz acceleration or 800 Hz gyro. This combination
was selected by the operator on 2026-11-24. Publication polls the latest raw
channels at 800 Hz, using the midpoint of the six reads as a host timestamp.
These are sequential sysfs reads, not hardware-synchronized buffered samples.
The publisher does not interpolate, repeat a cached message, or catch up missed
timer callbacks with fabricated sensor timestamps.

The RK3588 vendor accelerometer driver reports `in_accel_scale=0.179443359`,
100 times the SI scale calculated using 9.8 m/s^2. Its scale writes return I/O
errors. Startup verifies `ACC_RANGE` register 0x41 is 0x01 (6g), then conversion
uses `6 * 9.80665 / 32768` m/s^2 per count. Unexpected range/scale fails startup.

Canonical sources are in `/home/dogrobot/robot`. Deploy only this package,
`script/robot/configure_bmi088.sh`, and `systemd/roamerx-bmi088.service` into the
3588 overlay at `/home/firefly/dogrobot-runtime/install/bmi088-ros`; build there:

```bash
source /opt/ros/humble/setup.bash
colcon build --packages-select roamerx_bmi088 --cmake-args -DCMAKE_BUILD_TYPE=Release
sudo systemctl enable --now roamerx-bmi088.service
```

Deploy `bmi088_zenoh.json5` alongside the setup script. It connects directly to
the existing NX Zenoh router at `192.168.234.234:7447`, with shared memory
disabled on this cross-host connection. ROS logs use the writable overlay.

The factory serial IMU/eCAL publisher and `/imu/body` bridge are independent.
This service does not change navigation or mapping sensor selection.

## Generic Parameter Profile

`config/bmi088_generic.yaml` contains provisional defaults. The deployed
editable configuration is `/home/firefly/dogrobot-runtime/conf/bmi088.yaml`;
the systemd service passes it to ROS2 with `--params-file`. Keep measured
device configuration in that runtime file rather than overwriting the generic
profile in the package. Parameters are loaded at startup; restart only
`roamerx-bmi088.service` after editing the runtime file.
Runtime parameter changes are rejected so queried calibration values cannot
diverge from the correction actually used by the publisher.

The default acceleration and gyro biases are zero and correction matrices
are identity. Correction uses `matrix * (SI sample - bias)`, with row-major
matrices, acceleration bias in m/s^2 and gyro bias in rad/s. Measured scale
and cross-axis corrections can replace these entries later. Defaults preserve
the existing native sensor values. `calibration.intrinsics_calibrated`,
`calibration.temperature_calibrated` and `mounting.calibrated` remain false.
No temperature compensation is performed by this publisher.

Initial standard deviations are 0.1 m/s^2 and 0.01 rad/s per axis. The published
covariance diagonals are their squares: 0.01 and 0.0001. These are initial
tuning estimates, not measured uncertainty or a promise of device accuracy.
The `reference` group exposes Bosch's nominal noise, offset and temperature
drift specifications as ROS2 metadata. Those specifications are not used as
signed bias corrections or directly substituted for the sample covariance.

The mounting group contains zero translation and zero RPY as placeholders,
with `base_link` recorded as the intended parent frame. Those values are not
applied to the samples and no TF is broadcast. Output remains `bmi088_link`.
Replace the placeholders with measured mounting data before using them to
transform this sensor into the robot frame.

For a manual launch using the package's generic profile:

```bash
ros2 run roamerx_bmi088 bmi088_publisher --ros-args \
  --params-file "$(ros2 pkg prefix roamerx_bmi088)/share/roamerx_bmi088/config/bmi088_generic.yaml"
```

The generic profile follows the
[Bosch BMI088 datasheet, revision 1.9](https://www.bosch-sensortec.com/media/boschsensortec/downloads/datasheets/bst-bmi088-ds001.pdf).

## Hardware Validation (2026-11-24)

Built successfully on RK3588 and enabled `roamerx-bmi088.service` at boot.
Register readback: ACC_CONF 0xab (800 Hz), ACC_RANGE 0x01 (6g).
Gyro sysfs readback: 1000 Hz, 0.000266 rad/s per count (500 dps).
The NX subscriber received 7978 messages over 10 seconds (797.6 Hz), with
strictly increasing timestamps and a median interval of 1.249 ms. The largest
observed interval was 31.3 ms; this polled stream is not a hard real-time feed.
Mean acceleration norm was 9.642 m/s^2. No motion was commanded.

## Navigation Integration Prerequisite

The operator requested this as the primary route-navigation source, selected
by the navigation module. Existing localization already supports continuous
LIO as primary with NDT/RTK observations and health arbitration. A BMI088 LIO
profile needs the measured BMI088-to-body/LiDAR extrinsic before activation.
No such calibration was found in the repository or device configuration.
Current native acceleration averages approximately [-0.117, 9.372, -2.259]
m/s^2, so the existing body-IMU extrinsic cannot be copied onto this sensor.
Stationary gravity alone cannot determine the missing yaw or translation.
Do not label these raw axes `base_link` or promote the stream to the route
pose source until that transform is available. Raw IMU integration alone is
not a bounded-drift absolute position source.
