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

## Backups

- Edge SQLite: `runtime/nx-edge/data/edge-agent/edge-before-navigation-20261124-1034.db`.
- Cloud SQLite: `/opt/roamerx/shared/backups/navigation-20261124-093030.sqlite3`.

The new Edge column is additive. A code rollback can select the previous Edge
release and keep routes on `legacy` without restoring the live database.
