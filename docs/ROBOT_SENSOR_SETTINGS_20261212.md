# Robot Sensor Settings, 2026-12-12

## Device Findings

| Device | IMU | Current Information |
| --- | --- | --- |
| RK3588 serial body IMU | ICM-42688-P | `/dev/ttyS1`, 921600 baud, eCAL `attitude_data`, ROS `/imu/body`, service reports about 994 Hz |
| RK3588 SPI3 IMU | BMI088 | Accel 6g/800 Hz, gyro 500 deg/s/1000 Hz, ROS `/imu/bmi088` configured for 800 Hz, service mean about 795.8 Hz |
| RealSense D435i | BMI085, reported by SDK | Firmware 5.15.1.55, USB 2.1, images 640x480/15 fps; motion module is not enumerated |
| Livox MID-360 | ICM40609, manufacturer specification | Point cloud 10 Hz, IMU `/front_lidar/imu` observed at about 200 Hz |

The ICM-42688-P identity and MCU calibration validity were established in the
2026-11-24 factory firmware/runtime audit. The page dates that historical
calibration finding explicitly. Its current hardware ranges are not read
back and remain unknown. Supported ranges are identified as specifications.
No concurrent UART reader or MCU parameter writer is introduced.

BMI088 range, ODR and service reports are read from the RK3588 IIO interface
and service logs. The publisher's ROS parameters expose frame, target rate,
biases, matrices, covariance tuning and calibration flags. Intrinsic,
temperature and mounting calibration flags remain false; this profile is
`generic_defaults` and is not presented as measured calibration.

The RealSense unit reports BMI085 directly. Neither normal-user nor root SDK
enumeration exposes motion profiles, and the live ROS node has no
`enable_accel`/`enable_gyro` parameters. The page shows this state and disables
unsupported motion controls. This investigation does not establish a single
root cause for the missing motion module and does not enable it implicitly.

Livox names the IMU in its official
[MID-360 specifications](https://www.livoxtech.com/mid-360/specs).
The page identifies the chip model as a manufacturer specification and
distinguishes nominal IMU frequency from adjustable point-cloud frequency.

## Management Interface

Robot Management now includes RealSense IMU controls, a separate body-IMU
information region for the two RK3588 devices, and LiDAR/IMU information and
driver settings. Querying devices never stops their streams. Query results
can be cached with `persist_only` without dispatching configuration commands.

RealSense settings support the enumerated motion rates, enable flags, IMU
combination method and covariance values. Existing image settings are now
validated against supported profiles and applied through ROS services.
Success requires parameter readback; driver errors reach the operator.

LiDAR settings support publish frequency (5/10/20/50 Hz), reliability and
point-cloud/IMU queues. Saving changed parameters restarts an active LiDAR
driver and verifies startup readback. A stopped driver stays stopped and
uses the saved parameters at its next start. Active navigation tasks reject
LiDAR reconfiguration. IMU chip ODR is not offered as an adjustable field.

The body-IMU region is read-only. It exposes native transport, ROS topics,
frames, rates, ranges and calibration provenance without adding a factory
calibration writer. A fresh query also reads BMI088 correction parameters.

Runtime configurations:

- NX RealSense: `runtime/nx-edge/conf/realsense.yaml` (flat driver YAML).
- NX LiDAR: `runtime/nx-edge/conf/lidar.yaml` (ROS node parameter YAML).
- RK3588 BMI088: `/home/firefly/dogrobot-runtime/conf/bmi088.yaml` (unchanged).

## Verification And Deployment

72 Edge tests, nine backend tests and eight browser scenarios passed.
Desktop and 390px mobile screenshots were inspected. The production browser
scenarios intercept commands; separate authenticated live API checks passed
through cloud API, MQTT, Edge Agent and actual device queries. Saving the
current RealSense and LiDAR values succeeded with readback. Queries never
request a driver restart, and applying unchanged values did not request one.
A host reboot occurred during the work (15:19:52); the authenticated device
queries and current-configuration checks succeeded after that reboot.
No robot motion or physical calibration was performed.

Cloud migration `0098_sensor_device_settings` adds JSON caches/settings and
command choices. API and command worker were restarted; Edge Agent was
restarted to load the new command handlers. Frontend publication retained
existing hashed assets and incorporated the cloud's latest map-page changes.
Published entry: `index-e8cc1310.js`; robot page: `RobotsPage-082fb4b8.js`.

Code backups: `/opt/roamerx/shared/backups/sensor-management-20261212T145719/`.
The database snapshot is linked there and stored on the separate root volume
at `/var/backups/roamerx/sensor-management-20261212T145719.sqlite3` (mode 0600).
The incomplete snapshot that exhausted the application volume was removed;
no existing business data was deleted.
