# Multiscale NDT And LIO Drift Correction

Status: proposed design, 2026-12-27. Numerical values below are initial tuning
values, not measured acceptance results. This document does not change runtime
parameters or enable automatic loop application.

## Existing Integration

- Localization currently constructs one `NDT_OMP` registration with
  `ndt_resolution=0.15`. Source/global-map downsampling is also 0.15 m.
- The voxel covariance implementation requires at least 6 target points per
  cell. Equal downsampling and NDT cell sizes can leave too few samples in
  many cells; smaller NDT cells do not automatically mean better accuracy.
  Measure valid-cell coverage before replacing this setting.
- Existing LIO anchor correction already provides three-observation gates,
  dynamic covariance, motion restrictions and bounded correction rates.
- `global_optimization.ndt_*` and the legacy `ndt_factor_count` describe
  FAST-LIO keyframe-between factors. They are not NDT registration settings
  or proof that independent NDT constraints were computed.
- Existing historical manual optimization is SE(2). Full 3D repair requires
  the Pose3 backend and true 3D loop measurements.

Sources: [localization configuration](../robot/src/localization/localization/config/config.yaml),
[NDT factory](../robot/src/localization/localization/apps/localization_nodelet.cpp),
[NDT covariance grid](../robot/src/localization/ndt_omp/include/pclomp/voxel_grid_covariance_omp.h),
[graph configuration](../robot/src/slam/src/config/config.yaml), and
[historical optimization](../edge-agent/roamerx_edge/map_loop_closure.py).

## NDT Pyramid

All lengths are in metres. Source leaf size controls query downsampling;
target leaf size controls point reduction before building the Gaussian grid.
They are different from the NDT resolution.

| Level | NDT resolution | Source leaf | Target leaf | Max iterations | Step size | Transformation epsilon |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Outdoor wide-area, optional | 4.00 | 1.00 | 0.50 | 30 | 0.20 | 0.05 |
| Coarse | 2.00 | 0.50 | 0.25 | 30 | 0.20 | 0.05 |
| Medium | 1.00 | 0.25 | 0.15 | 25 | 0.10 | 0.02 |
| Fine | 0.50 | 0.15 | 0.10 | 20 | 0.05 | 0.01 |
| Dense refinement, optional | 0.25 | 0.08 | 0.05 | 20 | 0.05 | 0.005 |

`step_size` and `transformation_epsilon` are the ndt_omp optimizer's native
pose-step parameters; their pose norm mixes translation and Euler-angle
components. They are not a guaranteed translation/yaw capture radius or a
map accuracy specification. Final pose acceptance uses separate metre and
radian checks.

Common settings: DIRECT7 neighbor search, 2 CPU threads, minimum 6 target
points per cell, covariance eigenvalue inflation ratio 0.01. Retain the
library's covariance regularization and report original sample support;
regularization must not make a weak direction appear observable.

Downsampling cannot restore points already removed. Keep the 0.25 m level
disabled for targets exported at 0.15 m unless measured valid-cell coverage
supports it; preferably construct it from denser raw scans. A cell minimum
is a sample-count check, not a substitute for covariance conditioning.

## Three Execution Profiles

| Profile | Levels | Cadence and computation | Reference |
| --- | --- | --- | --- |
| Stable navigation | 0.50; add 1.00 on increased uncertainty | Up to 2 Hz, cached local targets, latest frame only | Validated static map |
| Stopped initialization/relocalization | 2.00 -> 1.00 -> 0.50, then optional VGICP | Asynchronous candidate worker; up to 5 Hz only if timing permits | Retrieved historical submap |
| Offline loop repair | Optional 4.00, then 2.00 -> 1.00 -> 0.50, optional dense refinement | Process keyframes offline; no real-time control deadline | Nonadjacent historical submap |

Coarse-to-fine passes propagate the previous result as the next initial guess.
Only a usable, finite, sufficiently supported result can seed the next level;
only the final validated result may correct the trajectory. Coarse NDT is a
local optimizer: it still needs a seed from LIO, a place descriptor, RTK or
an explicit set of bounded hypotheses.

Use an initial indoor target crop of 18 m XY radius and 4 m Z half-height,
centered on the candidate pose. Preserve the deployed 0.5-10 m, 240-degree
scan preprocessing when matching the existing indoor map. Different map
preprocessing needs a separate validated profile. Outdoor ROI and scales
must follow the actual outdoor acquisition range and density.

The NDT worker must not block LIO propagation. Prebuild/copy immutable target
grids outside the sensor callback, bound cache memory, cancel obsolete
candidates, and reject observations older than 0.5 s for moving correction.
An initial online performance target is job p95 <= 100 ms on NX; reduce the
schedule if this target is not met instead of accumulating stale work.

## Submap Library

Keep the existing 0.5 m/0.35 rad/1 s keyframe policy for the first evaluation.
Build a target around each selected keyframe using up to 3 adjacent frames
on either side, with all poses expressed in the target's local frame.
Use a short, motion-compensated query accumulation only when a single scan
has insufficient support; retain its acquisition time and motion history.

Each asset contains raw local points, raw anchor pose, timestamp, keyframe IDs,
Scan Context descriptor, per-level Gaussian cells, point counts, valid-cell
coverage, preprocessing/extrinsic fingerprints and parent map version.
Use Scan Context for Top-5 retrieval initially; its distance is a ranking
signal, not sufficient evidence of a valid loop. Exclude temporal neighbors
and any target data derived from the query itself.

Current keyframe PCDs are world-frame exports. Recover local geometry with
the recorded raw lidar pose before building descriptors or relative matches.
Build a new version of the target grids and update spatial pose indices after
graph optimization; never associate corrected poses with stale world grids.

## Geometry Acceptance

Compute a fixed-definition validation metric after registration. Do not compare
scores from different pyramid sampling levels as though they were identical.

Suggested initial indoor final gates:

| Check | Moving correction | Stopped recovery | Offline loop |
| --- | ---: | ---: | ---: |
| Inlier distance | 0.50 m | 0.50 m | 0.50 m |
| Inlier-only point distance RMSE | <= 0.20 m | <= 0.25 m | <= 0.25 m |
| Query-to-target inlier fraction | >= 0.60 | >= 0.50 | >= 0.50 |
| Target-to-query fraction in comparable visible ROI | >= 0.50 | >= 0.50 | >= 0.50 |
| Minimum inlier points | 200 | 300 | 500 |
| Stable independent observations | 3 | 3 | Adjacent-query support plus graph validation |

Reverse coverage must be evaluated in comparable range/FOV support, not over
an entire larger target submap. Report both coverage and inlier-only error;
small error with tiny overlap is not a valid match. These thresholds require
true/false correspondence labels across multiple bags before deployment.

Additional gates: finite transform; forward/reverse composition near identity
(initial limits 0.10 m and 2 deg); medium/fine solutions agree (initial limits
0.20 m and 3 deg); gravity-consistent orientation; plausible seed correction;
and acceptable geometry conditioning. Repeated corridors need distinctiveness
and multi-frame consistency, not a larger covariance weight.

PCL `getFitnessScore()` reports mean squared nearest-neighbor distance in m^2
when point coordinates are metres. It is not RMSE or NDT probability.
For the same evaluated point set, RMSE 0.20 m corresponds to MSE 0.04 m^2;
0.25 m corresponds to 0.0625 m^2. A custom inlier/visibility metric is not a
drop-in replacement for the existing full-cloud fitness thresholds of
0.10/0.40/2.00. Add separately named metrics and calibrate their gates.

Estimate correction covariance from calibrated residuals and supported
directions. Do not set covariance equal to a fitness score or blindly invert
an unscaled mixed-unit Hessian. Inflate uncertainty along weak directions;
reject a correction when the needed direction is unobservable.

## Online LIO Drift Correction

Use the validated static map as the absolute reference. Matching a scan to
the same live LIO map can improve local consistency, but it cannot remove
common global drift. In unexplored terrain, global drift needs independently
supported loop closure, quality-gated RTK or another absolute observation.

Let `T_A_B` map points from B to A, M be the map, O the continuous LIO odometry
frame and B the common robot body frame. Convert lidar/IMU/body poses with
the calibrated extrinsics before composing them. At the same acquisition time:

```text
C_M_O = T_M_B_ndt * inverse(T_O_B_lio)
T_M_B_output(t) = C_M_O_smoothed(t) * T_O_B_lio(t)
```

Update the existing LIO anchor and TF owner, preserving continuous local
odometry. Do not publish a second map->odom chain. Do not independently reset
the LIO pose while leaving its velocity, bias, local map and covariance in
their old frame. Backend feedback into a live LIO estimator requires a
separate coordinated state/map update contract.

Initial policy, retaining the existing conservative online correction bands:

- Residual below 0.30 m and 5 deg: monitor and avoid repeated anchor movement.
- Residual >= 0.30 m or >= 5 deg: require 3 fresh, independent, stable matches.
  Compare correction transforms or motion-compensated residuals across time,
  not the absolute coordinates of a moving robot.
- Moving correction requires speed <= 0.15 m/s, yaw rate <= 0.10 rad/s and
  route policy permission. Exclude final approach, avoidance and recovery.
  Keep maximum moving residual strictly below 1.00 m and 10 deg.
- Apply accepted moving corrections at <= 0.05 m/s and <= 3 deg/s. These
  limits describe coordinate correction, not physical robot speed commands.
- While stopped, the existing correction rates of 0.25 m/s and 8 deg/s are
  initial upper limits. Waypoint precision correction may be explicitly
  requested below the normal drift trigger threshold.
- Confirmed high-quality residual >= 1.00 m or >= 10 deg: stop task execution
  and use stopped relocalization; do not force a moving anchor adjustment.
  A poor/ambiguous NDT result establishes uncertainty, not a trustworthy drift
  magnitude. Failed quality gates cannot authorize a correction.
- Large stopped reinitialization requires place recognition, full geometry
  verification and repeated agreement. Never relax the moving gate to accept
  a kidnapped-robot or wrong-room hypothesis.

Retain one correction arbiter for NDT and RTK, with an initial minimum
correction interval of 1 s. Use RTK only when quality, timestamps, lever arm,
ENU origin and heading conventions are validated. Indoor RTK is not a repair
reference. LIO already integrates its IMU; the localization filter must not
independently integrate that same stream as an independent observation.

## Offline Drift And Loop Repair

Generate full SE(3) relative loop measurements from the multiscale matches.
Make source/target transform direction explicit and convert lidar-frame
measurements/covariances into the pose graph's IMU/body convention. Anchor
the graph gauge at the chosen map datum. Use LIO sequential factors and
verified loops, with quality-gated outdoor RTK and an explicitly consistent
IMU factor design. LIO and its IMU are correlated; avoid treating duplicated
information as independent, arbitrarily strong evidence.

Reuse the existing Pose3 GTSAM backend and Huber kernel (initial whitened
threshold 1.345). Loop information must reflect actual match uncertainty,
including full 6x6 ordering and frame transformation; the current legacy
SE(2) loop fields must not stand in for measured roll/pitch/Z constraints.

After graph validation, rebuild each raw world-frame keyframe as:

```text
p_world_optimized = T_world_lidar_optimized
                  * inverse(T_world_lidar_raw) * p_world_raw
```

Export a new point cloud, navigation grid, optimized trajectory, covariance
report and versioned NDT library. Preserve raw outputs and validate before
activation. Graph cost reduction alone is insufficient: compare held-out
scan alignment, wall thickness, loop seam error and trustworthy RTK residuals.
Do not use a universal small pose-correction cap to reject all genuine
long-route drift; audit correction size against route length and independent
constraints while guarding abrupt local discontinuities.

Geometry missing from the record cannot be reconstructed by NDT. Timing or
extrinsic errors and within-scan motion distortion need raw-bag reprocessing.
Z drift needs observable vertical structure, retained ground or a justified
height measurement; a featureless/degenerate scene has no parameter-only fix.

## Evaluation And Delivery

1. Measure current valid NDT cell coverage, supported points, source metrics
   and per-stage timing without changing pose output.
2. Compare 0.15 m baseline, 1.0->0.5 m and 2.0->1.0->0.5 m on the same bags.
   Label true and false matches, including repeated rooms and corridors.
3. Run candidate anchor corrections in shadow mode. Verify same-time frame
   composition, observation deduplication, latency and shared TF ownership.
4. Validate known 6D loop transforms and held-out map quality; then connect
   Pose3 historical optimization and point-cloud reconstruction.
5. Enable one profile at a time after independent-bag regression. Require no
   accepted labeled false loops, bounded online output correction rates and
   no propagation stalls. Report recall and failure cases rather than
   guaranteeing zero drift when no independent reference is observable.
