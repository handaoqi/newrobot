# Body IMU Waypoint Navigation

Routes opt in with `navigation_strategy=imu_waypoint_auto`. Existing routes and
snapshots default to `legacy`. FAST-LIO keeps `/front_lidar/imu`; the native body
stream `/imu/body` stays at its actual approximately 1 kHz rate.

## Independent Sources

The RTK adapter subscribes only to `/rtk_pvh`, clock mapping and map context.
It publishes antenna position and optional dual-antenna heading. It never reads
LIO, REAL or fused poses. A locked `gnss_origin.yaml` provides the fixed map
transform; the fusion node applies the configured antenna lever arm.
`/localization/rtk_observation` exposes this independent antenna pose as a
standard ROS pose/covariance message; an unavailable heading has large variance.

`/localization/lio_observation` is the actual registration measurement before
GNSS/UKF corrections, not `/odom/lio_localization` (which may contain RTK).
REAL requires RGB-D map relocalization; visual odometry alone is not absolute.

`/navigation/observations` carries source/id, original and normalized stamps,
clock generation, map version, position, optional yaw, planar covariance,
antenna flag and input provenance. Repeated ids cannot add precision.

## Runtime

The canonical navigation launch includes clock mapping, independent observation
adapters, the visual manager and the C++ GTSAM estimator. They remain passive
until Edge sends a leased `/navigation/automatic_policy`. Edge selects automatic
output using `/navigation/select_automatic` only after stationary calibration,
clock mapping and an absolute heading/position anchor are ready.

GTSAM integrates original body samples, optimizes at 20 Hz over five seconds and
publishes `/odom/navigation_fused` and `/odom/navigation_local` at 100 Hz.
The existing odometry selector and TF broadcaster retain sole ownership of the
public navigation topics and TF. Automatic mode preserves physical twist and
puts global corrections in `map -> odom`. The scan filter normalizes scan stamps
only in automatic mode. Transition waits for future-stamped legacy TF to expire.

An anchor handoff requests a stop and an acknowledgment tied to a handoff id;
the estimator does not apply the new anchor while awaiting acknowledgment.
Cruise can continue without a new external correction for up to 10 seconds or
10 metres of accumulated travel, whichever comes first. The limits are ROS
parameters `inertial_max_seconds` and `inertial_max_distance_m`. Travel integrates
estimated horizontal speed, so turns/reversals count and map-position corrections
do not consume the distance budget. Only an accepted external correction renews
the window; a waypoint change does not. Available healthy sources still provide
low-rate corrections. The status reports elapsed time, distance and both remaining
budgets, and the task localization panel displays the two counters.

The window is an upper bound, not a demonstrated accuracy guarantee. Cruise XY
sigma above `inertial_max_xy_sigma_m` (default 0.30 m), invalid time, lost body
samples or conflicting sources still cause an earlier safe hold. Raising the
cruise uncertainty limit requires an explicit operating accuracy decision; the
window alone does not establish 10-second or 10-metre inertial accuracy.
Approach and fine-stop phases retain the 0.30 m sigma gate and two-second external
anchor timeout. Fine arrival
requires fresh external observations and the full confidence bound inside
15 cm, plus 5 degrees when `require_yaw=true`; dedicated docking stays at 8 cm.

## Visual Maps

Set `ROAMERX_CAMERA_CALIBRATION` to a serial-specific calibration JSON (default
`runtime/nx-edge/conf/camera-extrinsic.json`). Set `camera_serial` for both
`navigation_real_observation` and `navigation_visual_manager` in the runtime
fusion YAML selected by `ROAMERX_NAVIGATION_FUSION_CONFIG`.

The canonical MappingAdapter captures a visual companion when calibration is
available. It packages `visual/rtabmap.db` and `visual/manifest.json` with the
LiDAR map. RGB-D/body/time recording is enabled when calibration is configured.
Missing calibration does not prevent LiDAR mapping.

Calibration and map alignment are separate: camera extrinsics cannot establish
the origin of a newly created visual map. New captures remain unavailable for
REAL until validated against the final LiDAR map. A camera calibration file has
`camera_serial` and `calibration` containing `version`, `validated`,
`excitation_valid`, `base_T_camera`, `translation_error_m`, `rotation_error_deg`.

`ros2 run roamerx_navigation_fusion visual_companion` provides:

- `calibrate --samples FILE --output FILE --version ID --serial SERIAL`:
  synchronized `map_T_body`, `visual_T_camera` and `time_errors_seconds` arrays;
  at least 30 pairs, non-degenerate rotation and held-out errors <=2 cm/1 degree.
- `supplement --map-dir DIR --map-version VERSION --serial SERIAL --calibration FILE`:
  capture a visual database for an existing LiDAR map without modifying its origin.
- `align --visual-dir DIR --map-version VERSION --samples FILE`:
  synchronized `map_T_body` and `visual_T_body` poses, `time_errors_seconds`,
  matching `map_version` and `final_map_verified=true`. Poses must be measured
  against the final saved LiDAR map. Hold-out errors must be <=2 cm/1 degree.
  Pending captures can bind to the deployed map version at this step.
- `localize --visual-dir DIR`: validate the companion and launch RTAB-Map.
  The automatic visual manager normally owns this lifecycle.

Calibration and map-alignment samples require actual acquisition. Do not use
identity transforms, copy another map's origin, or mark missing data validated.

## Verification And Rollout

Build the fusion, localization, body navigation and robot_navigo packages.
Run contract/math tests and the ROS integration test in domain 124 with
`ROAMERX_RUN_ROS_INTEGRATION=1`; never inject synthetic sensors into domain 24.
The integration test exercises 1 kHz input, fixed-lag marginalization, arrival
confirmation and external-anchor timeout without any motion publishers.

Keep routes on `legacy` through static/shadow verification. Enable one route
after camera/map prerequisites are satisfied as needed. Physical acceptance must
use the cloud command path, a confirmed clear test area and independent position
measurement. A covariance estimate alone does not prove 15 cm physical accuracy.
Rollback by selecting `legacy`; do not restart Webterm or interrupt its sessions.

Deployment checks and remaining acceptance items are recorded in
`navigation_body_fusion_verification_20261124.md`.
