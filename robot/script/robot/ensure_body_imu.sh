#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/home/dogrobot/robot}"
set +u
source /opt/ros/humble/setup.bash
source "${PROJECT_DIR}/install/setup.bash"
set -u
export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-24}"
export RMW_IMPLEMENTATION="${RMW_IMPLEMENTATION:-rmw_zenoh_cpp}"

ssh -o BatchMode=yes -o ConnectTimeout=8 3588 \
  'sudo -n systemctl start roamerx-body-imu.service'
sudo -n systemctl start roamerx-body-imu-navigation.service
echo "Body IMU bridge and independent INS service started; calibration requires three stationary seconds."
