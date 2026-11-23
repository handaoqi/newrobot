# RK3588 Body IMU Bridge

`attitude_data` (eCAL, local to RK3588) is forwarded one sample at a time to
`/imu/body` (`sensor_msgs/msg/Imu`, `base_link`, sensor-data QoS, depth 1000).
There is no publication timer, resampling, or repeated data.

An additional `/imu/body/windowed` output averages each five native samples
in C++, about 199 Hz on this robot. Every sample contributes; orientation-based
gravity is removed before averaging and restored for the last orientation,
so downstream gravity removal remains exact through a changing tilt. This
auxiliary stream keeps Python navigation consumers off the native 1 kHz path.

Hardware queried over SSH on 2026-11-24:

- The active body sensor is owned by factory `imu_daemon` on `/dev/ttyS1`,
  921600 baud. The separate IIO BMI088 currently runs at 100 Hz and is not read
  or reconfigured by this bridge.
- Factory filter integration step is 0.001 s; the live stream measures about
  994 samples/s. The bridge follows every arriving sample at this native rate.
- Acceleration is m/s^2, angular velocity is rad/s, including gravity in
  acceleration. Factory body axes are FLU (forward/left/up).
- `timestamp` comes from `eCAL::Time::GetNanoSeconds()` in the factory daemon.
  Preserve it as Unix nanoseconds. RK3588 is PPS synchronized; NX uses chrony.
  The existing LiDAR stream is in TAI, 37 s ahead of the body stream. NX
  currently runs about 2.24 s behind RK3588. The independent inertial filter
  maps source intervals to the NX clock internally and restores source UTC
  on its public output. Source selection aligns its navigation timestamp to
  the current LiDAR timeline, without changing FAST-LIO or system clocks.
- The factory daemon stores its physical XYZW array into protobuf fields
  named WXYZ. The bridge corrects that ordering and normalizes orientation.
  Yaw is relative and drifts. The independent INS integrates gyro/acceleration;
  the quaternion is used for gravity removal, not as an absolute map heading.

Build on RK3588, which has eCAL 5.13 and protobuf development packages:

```bash
source /opt/ros/humble/setup.bash
cd /home/firefly/roamerx-body-imu-bridge
colcon build --packages-select roamerx_body_imu_bridge --cmake-args -DCMAKE_BUILD_TYPE=Release
colcon test --packages-select roamerx_body_imu_bridge
colcon test-result --verbose
```

Install `robot/systemd/roamerx-body-imu.service` on RK3588 and enable it with
`sudo systemctl enable --now roamerx-body-imu.service`. Source the ROS setup
and run the following on NX to check rate, timestamp monotonicity, relative
sensor age, units, and frame:

```bash
python3 robot/script/robot/check_body_imu.py --reference-topic /front_lidar/imu --reference-offset 37
```

The unit permits memory locking for Zenoh's shared-memory allocator. The log reports source
and publication rates plus rejected samples every five seconds.

FAST-LIO for navigation and mapping uses `/front_lidar/imu`, its original
LiDAR-to-internal-IMU extrinsic, zero relative timestamp offset and 600
initialization samples. It does not subscribe to `/imu/body`.

The separate `roamerx_body_imu_navigation` package produces
`/odom/body_imu_ins` with robot_localization. Its source selector chooses
either LIO localization or this independent INS for the existing navigation
topics. See that package's README for calibration and switching commands.

No new physical lever-arm calibration or moving navigation validation was
performed by this change.

The existing charging/cooling policy stops factory `imu_daemon` and navigation.
During that state the bridge stays idle, publishes no fabricated samples, and
waits for eCAL to rediscover the source when normal operation resumes. The
post-validation automatic charging transition at 01:55 was preserved.

The existing LiDAR/NX clock difference also produces Nav2 scan/TF timestamp
warnings. The body INS clock mapping does not change global system clocks or
resolve those pre-existing warnings; moving navigation has not been validated.
