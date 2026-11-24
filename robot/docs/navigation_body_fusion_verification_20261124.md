# Navigation Fusion Verification: 2026-11-24

## Deployment

- Implementation commit: `094d1eb`.
- NX ROS packages are built and installed in `/home/dogrobot/robot`.
- Edge release: `/home/dogrobot/runtime/nx-edge/releases/094d1eb-navigation-body-fusion`.
  `current-edge` now selects this release. Its seven changed runtime modules
  match the repository. The previous release is retained at `f41388fc6339`.
- Cloud migration `0097_patrolroute_navigation_strategy` is applied; API and
  frontend are deployed. All 77 existing routes remain `legacy`.
- Webterm was not restarted; its existing process and sessions were preserved.

## Completed Checks

- Edge suite: 704 passed, 1 skipped; backend route/task tests: 44 passed.
- Contract, visual-map and clock tests; C++ fusion math and scan-filter tests.
- Route-strategy UI save test and desktop/mobile screenshots; frontend build.
- Isolated ROS domain 124: native 1 kHz input, stationary calibration with raw
  bias/vibration, fixed-lag optimization, public odometry, fine confirmation,
  acknowledged anchor handoff and external-anchor timeout.
- Regression checks for recent NTP probe selection and automatic LIO matching
  scheduling its point-cloud preprocessing before registration.
- Six canonical start/stop script tests, including executable matching that
  excludes the localization compiler.

Native recording on NX captured 13,853 body samples in approximately 14 seconds
at 994.52 Hz, with no backward source stamps or source gaps above 20 ms.
Raw body samples are preserved; FAST-LIO continues to use the LiDAR IMU.

An isolated replay of recorded IMU values and original sample intervals,
with synthetic absolute observations, completed calibration with 2,983 samples
and produced 984 fused poses at 99.35 Hz. It stayed in one initialized generation
and reached the fine-confirmation state. Maximum measured optimization time was
31.9 ms. Replay used a fixed 20 ms timestamp translation to accommodate the
playback simulation clock and explicit DDS QoS overrides for the Zenoh bag.
This replay does not validate live clock alignment, real RTK accuracy or docking.

## Remaining Acceptance

An earlier live static check exposed resets and stale independent LIO samples.
The follow-up fixes cover native-sample calibration, GTSAM initial bias
covariance, clock-map freshness and the LIO preprocessing scheduler. The full
live static check has not been repeated with all fixes loaded together.

At 27% battery the existing automatic charging controller entered cooling
standby and stopped navigation/sensors. BMS subsequently confirmed charging.
This state is preserved. Installed ROS changes will load on the next normal
navigation start; charging was not interrupted for further validation.

Active map 151 (`legacy-mapdata-151`) has neither `gnss_origin.yaml` nor a visual
companion. RTK is unavailable until its map transform is supplied. REAL requires
measured camera calibration and a visual map aligned to the final LiDAR map.
Missing prerequisites remain unavailable and are never replaced by LIO data
inside the RTK adapter.

After normal mode resumes, repeat stationary automatic selection, TF readiness,
continuous fused output and restoration to LIO before opting a route in.
The 15 cm / optional 5-degree target and 8 cm charging dock tolerance still need
physical acceptance through the cloud command path in a confirmed clear area.
No navigation goals or nonzero velocity commands were sent by this work.

## Cruise Window Update

Cruise now has configurable independent-inertial limits of 10 seconds and
10 metres, with the first exhausted budget causing hold. Accumulated estimated
horizontal travel includes reversals and excludes map-position jumps. Only a
successfully applied external correction renews the budget; changing waypoints
does not. Approach/fine stopping retain their external-anchor freshness gates.
Elapsed time and travel are visible in the task localization panel.

`inertial_max_xy_sigma_m` remains 0.30 m in production. In the isolated stationary
fixture this model uncertainty threshold is reached at about 1.8 seconds without
external constraints. That is a covariance result, not a measurement of real
hardware drift. The new 10-second/10-metre budget does not establish that the
robot can complete either interval within 0.30 m uncertainty. A larger cruising
accuracy allowance requires a separate operating decision and physical validation.

Runtime regression includes the default uncertainty guard and a test-only large
uncertainty ceiling that isolates the full 10-second time limit. The latter is
restricted to ROS domain 124 and does not change production tolerances. Coverage
includes reacquisition after an outage, retained budgets across waypoints,
fresh arrival evidence, and acknowledged anchor handoff. The estimator uses QR
factorization to handle the uncertainty contrast when absolute constraints return.

The updated native integration passed both uncertainty configurations without
resetting the estimator. Seven C++ math cases, 18 Edge source-readiness tests,
the production frontend build and the task-window Playwright check passed.
Desktop (1280x900) and mobile (390x844) screenshots were checked. The new frontend
is deployed; the ROS binary/config are installed for the next navigation start.
Charging standby remains active, and no physical walking test was performed.

## Backups

- Edge SQLite: `runtime/nx-edge/data/edge-agent/edge-before-navigation-20261124-1034.db`.
- Cloud SQLite: `/opt/roamerx/shared/backups/navigation-20261124-093030.sqlite3`.

The new Edge column is additive. A code rollback can select the previous Edge
release and keep routes on `legacy` without restoring the live database.
