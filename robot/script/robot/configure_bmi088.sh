#!/usr/bin/env bash
set -euo pipefail

ACCEL=/sys/bus/iio/devices/iio:device0
GYRO=/sys/bus/iio/devices/iio:device2
[[ "$(cat "$ACCEL/name")" == bmi088-accel ]]
[[ "$(cat "$GYRO/name")" == bmi088_gyro ]]
[[ "$(cat "$GYRO/buffer/enable")" == 0 ]]

# This vendor driver rejects scale writes. Its hardware default is already 6g.
# Verify the range register instead of accepting the incorrect sysfs SI scale.
range=$(awk '$1 == "41:" {print $2}' /sys/kernel/debug/regmap/spi3.1/registers)
if [[ "$range" != 01 ]]; then
  echo "BMI088 ACC_RANGE=$range, expected 01 (6g)" >&2
  exit 1
fi
printf '800\n' > "$ACCEL/in_accel_sampling_frequency"
printf '1000\n' > "$GYRO/in_anglvel_sampling_frequency"
[[ "$(cat "$ACCEL/in_accel_sampling_frequency")" == 800.000000 ]]
[[ "$(cat "$GYRO/in_anglvel_sampling_frequency")" == 1000 ]]
