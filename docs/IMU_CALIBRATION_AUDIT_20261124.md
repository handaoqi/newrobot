# IMU Calibration Audit, 2026-11-24

## Board BMI088

Verified hardware: SPI3, accelerometer 6g/800 Hz (ACC_RANGE 0x01,
ACC_CONF 0xab), gyro 500 dps/1000 Hz (0.000266 rad/s/count).
ROS output is `/imu/bmi088`, `bmi088_link`, 800 Hz; NX measured 797.6 Hz.
Acceleration conversion uses `6 * 9.80665 / 32768` m/s^2/count. Vendor
sysfs reports 0.179443359, 100 times its physical SI scale using 9.8 m/s^2.
Device-tree `accel_matrix` and `gyro_matrix` are both identity.

Inspected: supplied DOG URDF and SDK manual, motion-control configuration,
`/userdata/bak/calibration`, old vendor navigation packages, the factory
`imu_publisher` binary and `/ota/calibration_results.yaml`. The URDF has no
IMU link; device-tree matrices have no translation. OTA's
`lidar_front_to_imu_front` and `imu_front_to_base` are used with vendor
navigation's `/front_lidar/imu`, not the SPI3 sensor.

Online sources:

- [Bosch BMI088 product specification](https://www.bosch-sensortec.com/en/products/motion-sensors/imus/bmi088)
- [Bosch BMI088 datasheet, revision 1.9](https://www.bosch-sensortec.com/media/boschsensortec/downloads/datasheets/bst-bmi088-ds001.pdf)
- [ZsiBot support tooling](https://github.com/WisdomXXX/zs-support)
- [Community ZSL1 model documentation](https://github.com/aimer0222/himloco_lab_zsibot)

Bosch specifies 5460 LSB/g at 6g and 65.536 LSB/(deg/s) at 500 dps.
These are nominal conversion factors, not per-device calibration. No verified
board BMI088 bias, scale/misalignment, temperature calibration or mounting
rotation/translation was found. Online robot material does not establish this
robot's mounting transform. Stationary gravity alone cannot recover yaw,
translation or the full accelerometer calibration. These values remain
unmeasured and must not be substituted with another IMU's calibration.

The operator subsequently requested generic parameters pending real-device
calibration. `robot/src/tools/roamerx_bmi088/config/bmi088_generic.yaml` now
provides zero biases, identity correction matrices, initial covariance tuning,
datasheet reference specifications and zero mounting placeholders. The
publisher reads these values from the runtime ROS2 parameter file and applies
only intrinsic bias/matrix correction. All calibration flags remain false;
mounting placeholders are metadata, not a validated navigation transform.

After deployment, the NX subscriber received 3989 samples over approximately
5 seconds (796.0 Hz), with strictly increasing timestamps. Runtime parameter
queries confirmed `generic_defaults`, zero biases and all calibration flags
false. Acceleration covariance diagonals were 0.01 (m/s^2)^2; gyro covariance
diagonals were 0.0001 (rad/s)^2. These are provisional tuning values, not
measured noise. Startup-only parameter changes were rejected as intended;
replace measured values in `/home/firefly/dogrobot-runtime/conf/bmi088.yaml`
and restart `roamerx-bmi088.service` to apply a future calibration.

## Serial Body ICM-42688-P

Model evidence: `icm42688p` in the supplied IMU-board firmware. The factory
`imu_daemon` owns `/dev/ttyS1` at 921600 baud. Its parameter callback logs
`get imu param sucessful.` on receipt; the constructor separately checks a
calibration-valid flag before applying the matrices and biases.

Read-only `process_vm_readv` inspection of the running daemon confirmed:

- Parameters received = 1; calibration-valid flag = 1.
- Effective acceleration bias = `[0.0002640090, -0.0002999791, -0.0251199957]` g.
- Effective gyro bias = `[0.0022267071, -0.0019693251, -0.0005862569]` rad/s.
- Effective matrices match the MCU parameters.

Accelerometer matrix (row-major):

```text
 0.9988785982 -0.0044307685 -0.0013761683
 0.0004570312  0.9991392493 -0.0044886735
-0.0007174072  0.0051975097  0.9978662133
```

Gyroscope matrix (row-major):

```text
 0.9542348981  0.0007058773 -0.0052967393
-0.0041400795  0.9486005902  0.0036844437
-0.0014194382 -0.0018932644  0.9469366074
```

The active body rotation contains approximately -90 degrees yaw and small
tilt compensation. `pose_calibrate_param.yaml` contains the gravity reference
`init_acc: [-0.00346444, 0.00719471, 0.965413]`, not a full translation
calibration. The local `imu_calibrate_param.yaml` is absent, but active
intrinsic parameters come from the MCU. Absence of that file does not imply
absence of calibration. No dated turntable/six-position report or verified
temperature calibration range was found; `imu_temp_ctrl` in firmware alone
does not prove temperature compensation calibration.

Inspection did not stop the process, attach a debugger, alter memory, read
the serial device concurrently, write MCU parameters or command motion.

## Current Output

A 10-second ROS check received 9941 body samples (994 Hz). Mean gyro output
was `[0.0027387611, 0.0000085776, 0.0019649169]` rad/s. Mean acceleration norm
was 9.9032 m/s^2; orientation-based gravity removal left
`[0.0008676, -0.0099352, 0.0964182]` m/s^2. Controller-reported maximum speed
was 0.0051 m/s and yaw rate 0.0046 rad/s. This is a short near-stationary
diagnostic, not formal bias stability or temperature qualification.

Independent body INS reports `ready`, with 598 startup-calibration samples
at about 206 Hz. It estimates additional gyro bias and acceleration residual
after gravity removal. This software estimate is separate from MCU
calibration and does not establish the board BMI088 mounting transform.
