# Independent Body IMU Navigation

Two independent pipelines are available:

```text
LiDAR + /front_lidar/imu -> FAST-LIO -> NDT/VGICP localization -> /odom/lio_localization
/imu/body/windowed -> stationary calibration -> EKF -> /odom/body_imu_ins
                                      explicit source selection
                                      -> /odom/localization_odom -> Nav2 /odom/nav2
```

FAST-LIO keeps its LiDAR IMU, original extrinsic and 600-sample initialization.
The body IMU raw publisher remains native-rate (about 994 Hz on this robot).
The RK3588 C++ bridge averages each five native samples, accounting for
orientation-based gravity before averaging, and publishes `/imu/body/windowed`
at about 200 Hz. NX calibrates its bias and feeds the planar EKF at that rate;
odometry outputs at 100 Hz. Raw `/imu/body` remains native-rate. The EKF uses
no LiDAR, LIO, NDT, RTK or controller odometry measurements.
Its own frame is `body_imu_odom`; it does not publish TF.

The first three seconds must be stationary, with at least 540 window samples
(2700 native samples).
Gyro bias and acceleration bias after orientation-based gravity removal are
estimated during that interval. Invalid orientation, motion, source gaps and
clock discontinuities prevent or restart calibration. An interruption stops
valid odometry output; resumption requires calibration and explicit map
realignment before the body source can drive navigation again.

Raw source nanosecond timestamps and `/imu/body` are unchanged. The filter
uses a fixed source-to-NX clock offset estimated during calibration, preserving
source intervals; its public odometry restores source UTC. The selector adds
the current 37-second LiDAR TAI offset to body navigation output. This handles
the measured clock difference without changing system clocks.

Install `robot/systemd/roamerx-body-imu-navigation.service` on NX and enable it.
The RK3588 raw bridge remains a separate service. Both can wait idle while
the charging policy has stopped factory `imu_daemon`.

Navigation defaults to LIO on each localization launch. While navigation is
running, switch through the canonical entry point:

```bash
cd /home/dogrobot/robot
script/robot/start_navigation_real.sh select-source body_imu
script/robot/start_navigation_real.sh select-source lio
```

Equivalent ROS service: `/navigation/select_body_imu` (`std_srvs/srv/SetBool`),
true for body INS and false for LIO. A rejected switch leaves the current
source selected. `/navigation/odometry_source` reports selection and readiness.
Switching to body requires fresh, calibrated odometry and a trusted current
LIO map pose or a recent map-frame `/initialpose`. That pose determines a
one-time planar alignment; subsequent LIO motion does not correct the body INS.
`/initialpose` can explicitly realign a selected body source.

If the body estimate has expired, the canonical switching command invokes
`/body_imu_navigation/reset` (`std_srvs/srv/Trigger`) once and waits up to
15 seconds for stationary calibration. This resets only the independent
inertial filter, never FAST-LIO or factory motion control.

The selector is the sole publisher of `/odom/localization_odom`,
`/localization_info` and `/localization/decision` in the navigation launch.
LIO results remain on `/odom/lio_localization`, `/localization/lio_info` and
`/localization/lio_decision`. Nav2, platform pose telemetry and safety checks
therefore observe the selected source. The existing Nav2 broadcaster remains
the sole owner of navigation TF. No source switch publishes a navigation goal
or velocity command. Sources are never switched automatically.

Pure inertial position drifts. The default selection gate rejects XY standard
deviation above 0.8 m, yaw standard deviation above 15 degrees, or odometry
older than 0.2 seconds. Such loss reports localization status 4; body INS is
never persisted as a new absolute map seed. These limits bound the estimate;
they do not replace a moving hardware accuracy test.

Validation uses the real robot_localization EKF in isolated ROS Domain 124:
stationary bias calibration on the 200 Hz window stream, known acceleration,
source switching without LIO feedback, no TF publication, source outage,
recalibration and explicit reselection. No robot motion is commanded.

Hardware validation on 2026-11-24 measured about 996 Hz raw IMU, 199 Hz
window data and 98 Hz independent odometry. Stationary selection to body INS
reported status 3 for ten consecutive samples, then selection returned to LIO.
FAST-LIO's live subscription was `/front_lidar/imu` with 600 initialization
samples and zero relative time offset. Moving navigation accuracy is untested.

# BMI088 Geographic Display Pipeline

The separate `bmi088_geolocation.launch.py` uses the existing `/imu/bmi088`
stream. A bounded 10 ms mean feeds `imu_filter_madgwick`, stationary bias
calibration, and a full 3D `robot_localization` EKF. Outputs are
`/odom/bmi088_ins` and `/bmi088_geolocation/status`; TF publication is disabled.
The original body IMU navigation pipeline and hardware publisher are retained.

`roamerx-bmi088-geolocation.service` starts only these display filters. It does
not start or reset the RK3588 hardware publisher. The BMI088 mounting transform
is currently uncalibrated. Manual geographic alignment refers to the sensor X
axis; automatic body-heading alignment requires measured `mounting_yaw_deg`
and `mounting_calibrated=true` on the input node. Do not assume zero mounting yaw.

The geographic consumer rejects stale data, source/epoch changes and excessive
covariance. Pure inertial position uncertainty grows rapidly, so an active
filter is not by itself evidence that geographic estimates are usable. No
geographic result is supplied to navigation, and loss of INS does not schedule
an extra Google Geolocation query.
