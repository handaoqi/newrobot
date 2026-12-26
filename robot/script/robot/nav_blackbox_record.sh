#!/usr/bin/env bash
set -euo pipefail

# Lightweight navigation black-box recorder (~30-50 MB/hour).
# Records localization, RTK, LIO, cmd_vel, and arbiter decisions WITHOUT
# heavy point clouds or images so every navigation run can be replayed/audited.

BAG_ROOT="${NAV_BLACKBOX_DIR:-/home/dogrobot/runtime/nx-edge/data/rosbags/nav-blackbox}"
PID_FILE="/tmp/roamerx-nav-blackbox.pid"
LOG_FILE="/tmp/roamerx-nav-blackbox.log"

TOPICS=(
  /localization_info
  /localization/decision
  /localization/policy
  /status
  /odom/localization_odom
  /odom/lio_odom
  /lio_odometry/status
  /fix
  /rtk_pvh
  /uni_heading
  /rtk/ntrip_status
  /cmd_vel
  /cmd_vel_raw
  /teleop_cmd_vel
  /robot_motion_state
  /odometry/body_imu_filter
  /tf
  /tf_static
)

usage() {
  echo "Usage: $0 {start [label]|stop|status}"
}

is_running() {
  if [ -f "${PID_FILE}" ]; then
    local pid
    pid=$(cat "${PID_FILE}" 2>/dev/null || true)
    if [ -n "${pid}" ] && kill -0 "${pid}" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

cmd_start() {
  if is_running; then
    echo "nav-blackbox already running (pid=$(cat "${PID_FILE}"))"
    exit 0
  fi
  mkdir -p "${BAG_ROOT}"
  local label="${1:-nav}"
  local ts
  ts=$(date +%Y%m%d_%H%M%S)
  local out_dir="${BAG_ROOT}/${ts}_${label}"

  set +u
  source /opt/ros/humble/setup.bash
  source /home/dogrobot/robot/install/setup.bash
  set -u
  export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-24}"
  export RMW_IMPLEMENTATION="${RMW_IMPLEMENTATION:-rmw_zenoh_cpp}"

  setsid ros2 bag record -s mcap -o "${out_dir}" "${TOPICS[@]}" \
    >"${LOG_FILE}" 2>&1 < /dev/null &
  local pid=$!
  echo "${pid}" > "${PID_FILE}"
  echo "${out_dir}" > /tmp/roamerx-nav-blackbox.path
  sleep 1
  if kill -0 "${pid}" 2>/dev/null; then
    echo "nav-blackbox started: pid=${pid} dir=${out_dir}"
  else
    rm -f "${PID_FILE}"
    echo "nav-blackbox failed to start; see ${LOG_FILE}" >&2
    exit 1
  fi
}

cmd_stop() {
  if ! is_running; then
    rm -f "${PID_FILE}"
    echo "nav-blackbox not running"
    exit 0
  fi
  local pid
  pid=$(cat "${PID_FILE}")
  kill -INT "${pid}" 2>/dev/null || true
  for _ in $(seq 1 30); do
    if ! kill -0 "${pid}" 2>/dev/null; then
      break
    fi
    sleep 0.2
  done
  if kill -0 "${pid}" 2>/dev/null; then
    kill -TERM "${pid}" 2>/dev/null || true
  fi
  rm -f "${PID_FILE}"
  local bag_dir
  bag_dir=$(cat /tmp/roamerx-nav-blackbox.path 2>/dev/null || echo "")
  echo "nav-blackbox stopped: dir=${bag_dir}"
}

cmd_status() {
  if is_running; then
    local pid bag_dir size
    pid=$(cat "${PID_FILE}")
    bag_dir=$(cat /tmp/roamerx-nav-blackbox.path 2>/dev/null || echo "unknown")
    size=$(du -sh "${bag_dir}" 2>/dev/null | awk '{print $1}' || echo "0")
    echo "active pid=${pid} size=${size} dir=${bag_dir}"
  else
    echo "inactive"
  fi
}

case "${1:-status}" in
  start)  cmd_start "${2:-nav}" ;;
  stop)   cmd_stop ;;
  status) cmd_status ;;
  *)      usage; exit 1 ;;
esac
