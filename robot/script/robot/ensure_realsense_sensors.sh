#!/usr/bin/env bash
#
# Start/stop the Intel RealSense D435i driver so its five streams are available
# as ROS topics on the production domain (24 / rmw_zenoh_cpp).
#
#   ensure_realsense_sensors.sh          start the driver if not running, then
#                                        wait for the color and depth topics
#   ensure_realsense_sensors.sh stop     stop the driver process group
#
# The driver is optional for mapping/navigation, so callers should tolerate a
# start failure and continue on LiDAR+IMU (see ensure_mapping_sensors.sh).
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/home/dogrobot/robot}"
CONFIG_FILE="${REALSENSE_CONFIG_FILE:-${PROJECT_DIR}/config/realsense.yaml}"
RUNTIME_CONFIG_FILE="${REALSENSE_RUNTIME_CONFIG_FILE:-/home/dogrobot/runtime/nx-edge/conf/realsense.yaml}"
if [[ -z "${REALSENSE_CONFIG_FILE:-}" && -f "${RUNTIME_CONFIG_FILE}" ]]; then
  CONFIG_FILE="${RUNTIME_CONFIG_FILE}"
fi
WAIT_SECONDS="${REALSENSE_WAIT_SECONDS:-45}"

LOCK_FILE="${REALSENSE_LOCK_FILE:-/tmp/roamerx-realsense.lock}"
PID_FILE="${REALSENSE_PID_FILE:-/tmp/roamerx-realsense.pid}"
LOG_FILE="${REALSENSE_LOG_FILE:-/tmp/realsense.log}"
# Bracket one char so pgrep/pkill never match this script or its caller, whose
# command lines may contain the literal pattern string.
PROCESS_PATTERN='[r]ealsense2_camera_node'

# Serialize check-and-start so concurrent callers (login, mapping, navigation)
# cannot each spawn a driver before the other becomes visible to pgrep.
if [ "${REALSENSE_LOCK_HELD:-0}" != "1" ]; then
  exec flock --exclusive --close "${LOCK_FILE}" \
    env REALSENSE_LOCK_HELD=1 "$0" "$@"
fi

set +u
source /opt/ros/humble/setup.bash
source "${PROJECT_DIR}/install/setup.bash"
set -u
export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-24}"
export RMW_IMPLEMENTATION="${RMW_IMPLEMENTATION:-rmw_zenoh_cpp}"

stop() {
  local pid=""
  if [ -f "${PID_FILE}" ]; then
    pid="$(cat "${PID_FILE}" 2>/dev/null || true)"
  fi
  if [ -n "${pid}" ]; then
    # `setsid` made the launch a process-group leader; signal the group first,
    # then the bare pid to cover a job that never became a group leader.
    kill -TERM "-${pid}" 2>/dev/null || true
    kill -TERM "${pid}" 2>/dev/null || true
  fi
  rm -f "${PID_FILE}"
  # Fallback for a driver started outside this script (no pid file).
  pkill -TERM -f "${PROCESS_PATTERN}" 2>/dev/null || true
  echo "RealSense driver stopped"
}

wait_for_message() {
  local topic="$1"
  local label="$2"
  local deadline=$((SECONDS + WAIT_SECONDS))
  while (( SECONDS < deadline )); do
    # A fresh Zenoh ROS 2 subscriber needs several seconds for discovery.
    if timeout 8 ros2 topic echo "${topic}" --once >/dev/null 2>&1; then
      echo "${label} data OK: ${topic}"
      return 0
    fi
    sleep 0.5
  done
  echo "ERROR: ${label} has no fresh data on ${topic} within ${WAIT_SECONDS}s" >&2
  tail -n 30 "${LOG_FILE}" >&2 2>/dev/null || true
  return 1
}

case "${1:-start}" in
  stop)
    stop
    exit 0
    ;;
  start|"")
    ;;
  *)
    echo "usage: $0 [start|stop]" >&2
    exit 2
    ;;
esac

if pgrep -f "${PROCESS_PATTERN}" >/dev/null 2>&1; then
  echo "RealSense driver already running"
  exit 0
fi

if [ ! -f "${CONFIG_FILE}" ]; then
  echo "ERROR: RealSense config not found: ${CONFIG_FILE}" >&2
  exit 1
fi

# Root camera_namespace keeps topics under /camera/ instead of /camera/camera/.
setsid ros2 launch realsense2_camera rs_launch.py \
  camera_namespace:=/ \
  config_file:="${CONFIG_FILE}" \
  >"${LOG_FILE}" 2>&1 < /dev/null &
echo "$!" >"${PID_FILE}"

# Keep the lock until the driver is visible; a second caller would otherwise
# acquire the lock while `ros2 launch` is still resolving the node.
for _ in $(seq 1 50); do
  if pgrep -f "${PROCESS_PATTERN}" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

wait_for_message /camera/color/image_raw "RealSense color"
wait_for_message /camera/depth/image_rect_raw "RealSense depth"
