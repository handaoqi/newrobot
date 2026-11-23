#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/home/dogrobot/robot}"
SCRIPT_DIR="${SCRIPT_DIR:-${PROJECT_DIR}/script/robot}"
# Keep this aligned with the LiDAR/IMU cold-start readiness window.
WAIT_SECONDS="${WAIT_SECONDS:-90}"

SENSOR_LOCK_FILE="${NAVIGATION_SENSOR_LOCK_FILE:-/tmp/roamerx-navigation-sensors.lock}"
if [ "${NAVIGATION_SENSOR_LOCK_HELD:-0}" != "1" ]; then
  # Let flock retain the lock while this script runs, but close its lock fd in
  # the child.  The sensor helpers intentionally start long-lived background
  # processes; inheriting the fd there would keep the lock held forever after
  # this script returns and make every later navigation restart hang.
  exec flock --exclusive --close "${SENSOR_LOCK_FILE}" \
    env NAVIGATION_SENSOR_LOCK_HELD=1 "$0" "$@"
fi

set +u
source /opt/ros/humble/setup.bash
source "${PROJECT_DIR}/install/setup.bash"
set -u
export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-24}"
export RMW_IMPLEMENTATION="${RMW_IMPLEMENTATION:-rmw_zenoh_cpp}"

# A loop round can prepare Nav2 again only a few seconds after the previous
# round. The LiDAR, converter and filtered scan chain are resident processes
# in that case; running the cold-start readiness probes again makes Zenoh DDS
# discovery consume the full navigation wait budget. Require the complete
# resident process chain before taking the fast path; the sensor health node
# and Nav2 readiness checks remain the runtime data/health gate. Any missing
# process falls back to the complete mapping-sensor check below.
resident_sensor_chain_ready() {
  pgrep -f 'livox_driver_node' >/dev/null 2>&1 || return 1
  pgrep -f 'pointcloud_to_laserscan_node.*laser_scan_raw' >/dev/null 2>&1 || return 1
  pgrep -f 'self_filter_scan.py' >/dev/null 2>&1 || return 1
}

if resident_sensor_chain_ready; then
  echo "Navigation sensor process chain is resident; skipping cold-start probes."
else
  "${SCRIPT_DIR}/ensure_mapping_sensors.sh"
fi

bash "${SCRIPT_DIR}/ensure_body_imu.sh"

# Restart an older converter instead of silently retaining its previous height
# policy after a navigation-only restart.
if pgrep -f 'pointcloud_to_laserscan_node.*laser_scan_raw' >/dev/null 2>&1 \
  && ! pgrep -f 'pointcloud_to_laserscan_node.*min_height:=0.50' >/dev/null 2>&1; then
  pkill -TERM -f 'pointcloud_to_laserscan_node.*laser_scan_raw' || true
  for _ in {1..20}; do
    pgrep -f 'pointcloud_to_laserscan_node.*laser_scan_raw' >/dev/null 2>&1 || break
    sleep 0.1
  done
fi
if ! pgrep -f 'pointcloud_to_laserscan_node.*laser_scan_raw' >/dev/null 2>&1; then
  setsid ros2 run pointcloud_to_laserscan pointcloud_to_laserscan_node --ros-args \
    -r cloud_in:=/front_lidar -r scan:=/laser_scan_raw \
    -p target_frame:=base_link -p transform_tolerance:=0.35 \
    -p min_height:=0.50 -p max_height:=1.60 \
    -p angle_min:=-3.14159 -p angle_max:=3.14159 -p angle_increment:=0.0087 \
    -p scan_time:=0.1 -p range_min:=0.18 -p range_max:=4.0 \
    -p use_inf:=true -p inf_epsilon:=1.0 \
    >/tmp/pointcloud_to_laserscan.log 2>&1 < /dev/null &
fi

FILTER_SCRIPT="${PROJECT_DIR}/src/navigation/src/robot_navigo/scripts/self_filter_scan.py"
if [ ! -f "${FILTER_SCRIPT}" ]; then
  echo "ERROR: self-filter script not found: ${FILTER_SCRIPT}" >&2
  exit 1
fi

if ! pgrep -f 'self_filter_scan.py' >/dev/null 2>&1; then
  setsid python3 "${FILTER_SCRIPT}" --ros-args \
    -r scan_in:=/laser_scan_raw -r scan_out:=/laser_scan \
    -p self_x_min:=0.10 -p self_x_max:=0.46 \
    -p self_y_min:=-0.19 -p self_y_max:=0.10 \
    >/tmp/self_filter_scan.log 2>&1 < /dev/null &
fi

if ! pgrep -f '/sensor_health_monitor($| )' >/dev/null 2>&1; then
  setsid ros2 run robot_navigo sensor_health_monitor \
    >/tmp/sensor_health_monitor.log 2>&1 < /dev/null &
fi

scan_ready=false
scan_deadline=$((SECONDS + WAIT_SECONDS))
while (( SECONDS < scan_deadline )); do
  # Give a newly-created Zenoh subscriber enough time to discover the scan
  # publisher before deciding the conversion chain is unavailable.
  if timeout 6 ros2 topic echo /laser_scan --once \
      --qos-reliability best_effort >/dev/null 2>&1; then
    scan_ready=true
    break
  fi
  sleep 0.5
done
if [ "${scan_ready}" != "true" ]; then
  echo "ERROR: navigation laser scan has no data on /laser_scan" >&2
  tail -n 30 /tmp/pointcloud_to_laserscan.log >&2 2>/dev/null || true
  tail -n 30 /tmp/self_filter_scan.log >&2 2>/dev/null || true
  exit 1
fi

echo "Navigation sensors OK: /front_lidar, /imu/body (native 1 kHz), /laser_scan"
