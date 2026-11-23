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
python3 "${PROJECT_DIR}/script/robot/check_body_imu.py" \
  --duration 1 --timeout "${WAIT_SECONDS:-15}" \
  --reference-topic /front_lidar/imu --reference-offset 37
