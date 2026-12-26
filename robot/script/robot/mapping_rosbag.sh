#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/home/dogrobot/robot}"
BAG_ROOT="${BAG_ROOT:-/home/dogrobot/runtime/nx-edge/data/rosbags/mapping}"
STATE_DIR="${STATE_DIR:-/tmp/roamerx_mapping_rosbag-${UID:-$(id -u)}}"
MIN_FREE_GB="${MIN_FREE_GB:-10}"
# Retention runs only when the disk is close to the refusal threshold below.
# Steady-state recording never deletes anything; this exists so that running
# out of space degrades into "the oldest unreferenced bags go" instead of
# "mapping stops working".
PRUNE_TOOL="${PRUNE_TOOL:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/prune_runtime_storage.py}"
PRUNE_ENABLED="${PRUNE_ENABLED:-1}"
BAG_KEEP_RECENT="${BAG_KEEP_RECENT:-10}"
BAG_MAX_AGE_DAYS="${BAG_MAX_AGE_DAYS:-30}"
BAG_MAX_TOTAL_GIB="${BAG_MAX_TOTAL_GIB:-20}"
PRUNE_AFTER_STOP="${PRUNE_AFTER_STOP:-0}"
MAX_SESSION_GIB="${MAX_SESSION_GIB:-0}"
RESOURCE_METRICS_ENABLED="${RESOURCE_METRICS_ENABLED:-0}"
RESOURCE_INTERVAL_SECONDS="${RESOURCE_INTERVAL_SECONDS:-1}"
TEGRASTATS_BIN="${TEGRASTATS_BIN:-/usr/bin/tegrastats}"
PIDSTAT_BIN="${PIDSTAT_BIN:-/usr/bin/pidstat}"
RESOURCE_SUMMARY_TOOL="${RESOURCE_SUMMARY_TOOL:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/summarize_navigation_resources.py}"
# Mapping records all sensor streams by default. The full-camera profile uses
# realtime Zstd/Fastest; the older navigation-only profile used Zstd/Slow.
# The config file is mandatory: `-s mcap` alone enables no compression.
# Set ROSBAG_STORAGE=sqlite3 to fall back; readers dispatch
# on metadata.yaml, so the two formats coexist and old .db3 bags stay readable.
ROSBAG_STORAGE="${ROSBAG_STORAGE:-mcap}"
ROSBAG_STORAGE_CONF="${ROSBAG_STORAGE_CONF:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/rosbag_storage_mapping_all.yaml}"
ROSBAG_MAX_BAG_SIZE_BYTES="${ROSBAG_MAX_BAG_SIZE_BYTES:-2147483648}"
PRUNE_TRIGGER_GB="${PRUNE_TRIGGER_GB:-$((MIN_FREE_GB * 2))}"
PID_FILE="${STATE_DIR}/recorder.pid"
SESSION_FILE="${STATE_DIR}/session.env"
LOG_FILE="${STATE_DIR}/recorder.log"
TEGRASTATS_PID_FILE="${STATE_DIR}/tegrastats.pid"
PIDSTAT_PID_FILE="${STATE_DIR}/pidstat.pid"
QUOTA_PID_FILE="${STATE_DIR}/quota-monitor.pid"
# Kept beside the bags rather than in STATE_DIR: the state dir is under /tmp and
# is per-uid, and the Edge Agent has to be able to find this report to report
# deletions upstream. The leading dot keeps it out of the session scan.
RETENTION_REPORT="${RETENTION_REPORT:-${BAG_ROOT}/.retention.json}"
ROSBAG_EXTRA_TOPICS="${ROSBAG_EXTRA_TOPICS:-}"
ROSBAG_RECORD_ALL="${ROSBAG_RECORD_ALL:-1}"
RECORDING_MANIFEST_TOOL="${RECORDING_MANIFEST_TOOL:-/home/dogrobot/edge-agent/roamerx_edge/recording_manifest.py}"

mkdir -p "${BAG_ROOT}" "${STATE_DIR}"
if [ ! -w "${STATE_DIR}" ]; then
  echo "ERROR: rosbag state directory is not writable by $(id -un): ${STATE_DIR}" >&2
  echo "Set STATE_DIR to a writable per-user directory and retry." >&2
  exit 1
fi

export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-24}"
export RMW_IMPLEMENTATION="${RMW_IMPLEMENTATION:-rmw_zenoh_cpp}"

is_running() {
  [ -f "${PID_FILE}" ] && kill -0 "$(cat "${PID_FILE}")" 2>/dev/null
}

load_session() {
  BAG_DIR=""
  METRICS_DIR=""
  STARTED_AT_UNIX="0"
  STOPPED_AT_UNIX="0"
  if [ -f "${SESSION_FILE}" ]; then
    # Values are generated locally and shell-escaped before being written.
    source "${SESSION_FILE}"
  fi
}

print_status() {
  load_session
  local running=false pid=0 size=0 duration=0
  if is_running; then
    running=true
    pid="$(cat "${PID_FILE}")"
  fi
  if [ -n "${BAG_DIR}" ] && [ -d "${BAG_DIR}" ]; then
    size="$(du -sb "${BAG_DIR}" 2>/dev/null | awk '{print $1}')"
  fi
  if [ "${STARTED_AT_UNIX:-0}" -gt 0 ] 2>/dev/null; then
    local end_time
    end_time="${STOPPED_AT_UNIX:-0}"
    [ "${end_time}" -gt 0 ] 2>/dev/null || end_time="$(date +%s)"
    duration=$(( end_time - STARTED_AT_UNIX ))
  fi
  local metrics_running=false
  if { [ -f "${TEGRASTATS_PID_FILE}" ] && kill -0 "$(cat "${TEGRASTATS_PID_FILE}")" 2>/dev/null; } ||
     { [ -f "${PIDSTAT_PID_FILE}" ] && kill -0 "$(cat "${PIDSTAT_PID_FILE}")" 2>/dev/null; }; then
    metrics_running=true
  fi
  python3 - "${running}" "${pid}" "${BAG_DIR}" "${STARTED_AT_UNIX:-0}" "${duration}" "${size:-0}" "${LOG_FILE}" "${METRICS_DIR}" "${metrics_running}" <<'PY'
import json
import sys
from pathlib import Path

integrity = None
quota = None
if sys.argv[3]:
    report = Path(sys.argv[3]) / "recording_manifest.yaml"
    if report.is_file():
        try:
            import yaml
            detail = yaml.safe_load(report.read_text()) or {}
            integrity = {key: detail.get(key) for key in (
                "sensor_coverage_complete", "missing_required_topics",
                "missing_sensor_groups", "zero_message_topics", "drop_detection",
            )}
        except Exception as exc:
            integrity = {"error": str(exc)}
    quota_path = Path(sys.argv[3]) / "system_metrics" / "recording_quota.json"
    if quota_path.is_file():
        try:
            quota = json.loads(quota_path.read_text())
        except (ValueError, OSError) as exc:
            quota = {"error": str(exc)}

print(json.dumps({
    "running": sys.argv[1] == "true",
    "pid": int(sys.argv[2]),
    "bag_dir": sys.argv[3] or None,
    "started_at_unix": int(sys.argv[4]),
    "duration_seconds": max(0, int(sys.argv[5])),
    "size_bytes": int(sys.argv[6]),
    "log_path": sys.argv[7],
    "metrics_dir": sys.argv[8] or None,
    "metrics_running": sys.argv[9] == "true",
    "recording_integrity": integrity,
    "recording_stop_reason": quota,
}, ensure_ascii=False))
PY
}

run_prune() {
  # $1: "apply" to actually delete, anything else for a dry run.
  # $2+: extra flags for the retention tool.
  # The JSON report goes to stdout; callers that own stdout must redirect it.
  local mode="$1"
  shift
  if [ ! -f "${PRUNE_TOOL}" ]; then
    echo "ERROR: retention tool not found: ${PRUNE_TOOL}" >&2
    return 1
  fi
  local -a args=(
    "${PRUNE_TOOL}" --bag-root "${BAG_ROOT}"
    --bag-keep-recent "${BAG_KEEP_RECENT}"
    --bag-max-age-days "${BAG_MAX_AGE_DAYS}"
    --bag-max-total-gib "${BAG_MAX_TOTAL_GIB}"
  )
  local in_flight
  # The bag being written right now is the one deletion would hurt most, and
  # it is too new to be referenced by any map manifest yet.
  in_flight="$( { load_session; is_running && printf '%s' "${BAG_DIR}"; } )" || true
  [ -n "${in_flight}" ] && args+=(--exclude "${in_flight}")
  [ "${mode}" = "apply" ] && args+=(--apply)
  args+=("$@")
  python3 "${args[@]}"
}

stop_pid_file() {
  local pid_file="$1" signal="${2:-INT}" pid
  [ -f "${pid_file}" ] || return 0
  pid="$(cat "${pid_file}")"
  if kill -0 "${pid}" 2>/dev/null; then
    kill -"${signal}" "${pid}" 2>/dev/null || true
    for _ in $(seq 1 20); do
      kill -0 "${pid}" 2>/dev/null || break
      sleep 0.1
    done
    kill -TERM "${pid}" 2>/dev/null || true
  fi
  rm -f "${pid_file}"
}

start_resource_metrics() {
  [ "${RESOURCE_METRICS_ENABLED}" = "1" ] || return 0
  METRICS_DIR="${BAG_DIR}/system_metrics"
  mkdir -p "${METRICS_DIR}"
  local tegra_available=false pidstat_available=false
  if [ -x "${TEGRASTATS_BIN}" ]; then
    tegra_available=true
    setsid "${TEGRASTATS_BIN}" --interval "$((RESOURCE_INTERVAL_SECONDS * 1000))" \
      >"${METRICS_DIR}/tegrastats.log" 2>"${METRICS_DIR}/tegrastats.stderr.log" < /dev/null &
    printf '%s\n' "$!" >"${TEGRASTATS_PID_FILE}"
  else
    echo "WARNING: tegrastats unavailable: ${TEGRASTATS_BIN}" >&2
  fi
  if [ -x "${PIDSTAT_BIN}" ]; then
    pidstat_available=true
    setsid stdbuf -oL "${PIDSTAT_BIN}" -h -u -r -d -p ALL "${RESOURCE_INTERVAL_SECONDS}" \
      >"${METRICS_DIR}/pidstat.log" 2>"${METRICS_DIR}/pidstat.stderr.log" < /dev/null &
    printf '%s\n' "$!" >"${PIDSTAT_PID_FILE}"
  else
    echo "WARNING: pidstat unavailable; install the sysstat package" >&2
  fi
  python3 - "${METRICS_DIR}/sampler.json" "${tegra_available}" "${pidstat_available}" \
    "${RESOURCE_INTERVAL_SECONDS}" "${MAX_SESSION_GIB}" <<'PY'
import json
import sys
import time

with open(sys.argv[1], "w", encoding="utf-8") as handle:
    json.dump({
        "schema": "roamerx.navigation-resource-sampler.v1",
        "started_at_unix": round(time.time(), 3),
        "sample_interval_seconds": int(sys.argv[4]),
        "tegrastats_available": sys.argv[2] == "true",
        "pidstat_available": sys.argv[3] == "true",
        "max_session_gib": float(sys.argv[5]),
    }, handle, ensure_ascii=False, indent=2)
    handle.write("\n")
PY
}

start_quota_monitor() {
  local recorder_pid="$1" limit_bytes
  mkdir -p "${METRICS_DIR}"
  limit_bytes="$(python3 - "${MAX_SESSION_GIB}" <<'PY'
import sys
print(int(float(sys.argv[1]) * 1024 ** 3))
PY
)"
  python3 - "${recorder_pid}" "${BAG_DIR}" "${limit_bytes}" "${METRICS_DIR}/recording_quota.json" "${MIN_FREE_GB}" <<'PY' \
    >"${METRICS_DIR}/quota-monitor.log" 2>&1 &
import json
import os
import signal
import shutil
import sys
import time

pid = int(sys.argv[1])
bag_dir = sys.argv[2]
limit = int(sys.argv[3])
report = sys.argv[4]
min_free_bytes = int(float(sys.argv[5]) * 1024 ** 3)

def size_bytes():
    total = 0
    for root, _dirs, files in os.walk(bag_dir):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total

while True:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        break
    used = size_bytes() if limit else None
    free_bytes = shutil.disk_usage(bag_dir).free
    if (limit and used >= limit) or free_bytes < min_free_bytes:
        payload = {
            "schema": "roamerx.navigation-recording-quota.v1",
            "exceeded": True,
            "reason": "disk_low" if free_bytes < min_free_bytes else "session_limit",
            "free_bytes": free_bytes,
            "min_free_bytes": min_free_bytes,
            "limit_bytes": limit,
            "observed_bytes": used,
            "stopped_at_unix": round(time.time(), 3),
        }
        temporary = report + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary, report)
        try:
            os.killpg(pid, signal.SIGINT)
        except (ProcessLookupError, PermissionError):
            try:
                os.kill(pid, signal.SIGINT)
            except ProcessLookupError:
                pass
        break
    time.sleep(5)
PY
  printf '%s\n' "$!" >"${QUOTA_PID_FILE}"
}

stop_resource_metrics() {
  stop_pid_file "${TEGRASTATS_PID_FILE}"
  stop_pid_file "${PIDSTAT_PID_FILE}"
  if [ -n "${METRICS_DIR:-}" ] && [ -d "${METRICS_DIR}" ] && [ -f "${RESOURCE_SUMMARY_TOOL}" ]; then
    if ! python3 "${RESOURCE_SUMMARY_TOOL}" \
      --tegrastats "${METRICS_DIR}/tegrastats.log" \
      --pidstat "${METRICS_DIR}/pidstat.log" \
      --output "${METRICS_DIR}/resource_summary.json"; then
      echo "WARNING: failed to summarize task resource metrics" >&2
    fi
  fi
}

reclaim_space_if_needed() {
  local available_gb trigger_kb available_kb
  available_kb="$(df -Pk "${BAG_ROOT}" | awk 'NR==2 {print $4}')"
  trigger_kb=$((PRUNE_TRIGGER_GB * 1024 * 1024))
  if [ "${PRUNE_ENABLED}" != "1" ] || [ "${available_kb}" -ge "${trigger_kb}" ]; then
    return 0
  fi
  available_gb=$((available_kb / 1024 / 1024))
  echo "NOTICE: ${available_gb}GB free is under the ${PRUNE_TRIGGER_GB}GB retention trigger; pruning old recordings" >&2
  # Bags only. Map sessions are addressable by name from the cloud platform
  # (map_activation_adapter._resolve_source_dir resolves map_dir/<version>),
  # so removing one is a decision for an operator with the platform's map list
  # in front of them - `mapping_rosbag.sh prune --apply` does that on request.
  if ! run_prune apply --skip-maps >"${RETENTION_REPORT}" 2>>"${LOG_FILE}"; then
    # Never block a recording on cleanup: the free-space gate below is still
    # the authority on whether there is room.
    echo "WARNING: retention pass failed; see ${LOG_FILE}" >&2
    return 0
  fi
  python3 - "${RETENTION_REPORT}" >&2 <<'PY'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        report = json.load(handle)
except (OSError, ValueError) as exc:
    print(f"WARNING: unreadable retention report: {exc}")
    raise SystemExit(0)

freed = report.get("reclaimed_bytes", 0) / 1024 ** 3
for root in report.get("roots", []):
    for entry in root.get("deleted", []):
        print(f"RECLAIMED {entry['path']} "
              f"({entry['size_bytes'] / 1024 ** 3:.2f}GiB, {entry['reason']})")
print(f"RECLAIMED total {freed:.2f}GiB across {report.get('failed_count', 0)} failures")
PY
}

start_recording() {
  if is_running; then
    print_status
    return 0
  fi
  rm -f "${PID_FILE}"
  local available_kb required_kb label stamp bag_dir
  reclaim_space_if_needed
  available_kb="$(df -Pk "${BAG_ROOT}" | awk 'NR==2 {print $4}')"
  required_kb=$((MIN_FREE_GB * 1024 * 1024))
  if [ "${available_kb}" -lt "${required_kb}" ]; then
    echo "ERROR: less than ${MIN_FREE_GB}GB free under ${BAG_ROOT} after retention" >&2
    exit 2
  fi
  label="${1:-mapping}"
  label="$(printf '%s' "${label}" | tr -cd '[:alnum:]_.-' | cut -c1-48)"
  [ -n "${label}" ] || label="mapping"
  stamp="$(date +%Y%m%d_%H%M%S)"
  bag_dir="${BAG_ROOT}/${stamp}_${label}"
  BAG_DIR="${bag_dir}"
  METRICS_DIR="${bag_dir}/system_metrics"

  set +u
  source /opt/ros/humble/setup.bash
  source "${PROJECT_DIR}/install/setup.bash"
  set -u

  # Both phases run robot_slam, so the odometry below is always available.
  # /odom/lio_odom and /slam_odom carry the same FAST-LIO2 frontend pose:
  # mapping_alg.cpp publish_odometry() copies odomAftMapped into both and only
  # relabels frame_id (map->body vs lio_odom->base_link). Both are still worth
  # recording because the localization UKF subscribes to /odom/lio_odom
  # specifically (config.yaml lio_primary.topic), so a replay has to reproduce
  # that topic's own stream and arrival timing.
  # /odom/localization_odom changes owner by phase: robot_slam republishes
  # odomAftMapped on it while mapping, and the localization UKF owns it during
  # navigation (mapping_alg.cpp only creates that publisher when
  # !frontend.odometry_only).
  #
  # The /slam/* group is the only record of what the GTSAM backend did; the
  # frontend never sees its result (publish_odometry logs
  # frontend_pose_correction=disabled), so loop closure is invisible in the three
  # odometry topics above. global_optimized_path is the whole corrected
  # trajectory to diff against /path, global_optimized_odom adds the covariance
  # for its last pose, and global_optimization_status is the staged JSON carrying
  # loop_closure_count and the per-class factor counts. All three fire only from
  # writeGlobalOptimizationOutputs()/globalOptimizeCallBack() at map save, so the
  # recorder has to still be running when the session is saved.
  # divergence_event is not save-time and not mapping-only: it fires whenever
  # SLAM drops into SAFE_HOLD, including under frontend.odometry_only during
  # navigation.
  # The two String topics are published transient_local depth 1; rosbag2 adapts
  # to the offered QoS, and a transient_local publisher satisfies a volatile
  # subscriber, so no --qos-profile-overrides is needed.
  local -a topics=(
    /front_lidar
    /front_lidar/imu
    # Preserve commanded and executed motion context so an offline optimizer
    # can distinguish an estimator velocity glitch from a real stop/reverse.
    /cmd_vel_raw
    /cmd_vel
    /teleop_cmd_vel
    /mode_switch_cmd
    /highlevel_robotstate
    /robot_motion_state
    /fix
    /rtk_pvh
    /rtk/ntrip_status
    # Source headers use different clock domains; retain their measured mapping
    # even when no camera extrinsic file is installed.
    /navigation/clock_mapping
    /odom/lio_odom
    /odom/localization_odom
    /slam_odom
    /slam/global_optimized_odom
    /slam/global_optimized_path
    /slam/global_optimization_status
    /slam/divergence_event
    /tf
    /tf_static
  )
  if [ -n "${ROSBAG_EXTRA_TOPICS}" ]; then
    local -a extra_topics
    read -r -a extra_topics <<<"${ROSBAG_EXTRA_TOPICS}"
    topics+=("${extra_topics[@]}")
  fi
  if [ -f "${ROAMERX_CAMERA_CALIBRATION:-/home/dogrobot/runtime/nx-edge/conf/camera-extrinsic.json}" ]; then
    topics+=(/camera/color/image_raw /camera/color/camera_info
      /camera/aligned_depth_to_color/image_raw /camera/aligned_depth_to_color/camera_info
      /real/odom /real/odom_info /real/info /imu/body /navigation/clock_mapping)
  fi

  # Only mcap reads this file; passing it with -s sqlite3 makes rosbag2 abort.
  local -a storage_args=(-s "${ROSBAG_STORAGE}")
  if [ "${ROSBAG_MAX_BAG_SIZE_BYTES}" -gt 0 ] 2>/dev/null; then
    storage_args+=(--max-bag-size "${ROSBAG_MAX_BAG_SIZE_BYTES}")
  fi
  if [ "${ROSBAG_STORAGE}" = "mcap" ]; then
    if [ -f "${ROSBAG_STORAGE_CONF}" ]; then
      storage_args+=(--storage-config-file "${ROSBAG_STORAGE_CONF}")
    else
      # Recording uncompressed is far better than not recording, but the whole
      # point of mcap here is the compression, so say so.
      echo "WARNING: ${ROSBAG_STORAGE_CONF} is missing; mcap will not compress" >&2
    fi
  fi

  # Discover every sensor stream, not unrelated action/debug topics whose
  # vendor message support may be absent. Raw images supersede transports.
  local -a selection_args=("${topics[@]}")
  if [ "${ROSBAG_RECORD_ALL}" = "1" ]; then
    local explicit_topics_pattern
    explicit_topics_pattern="$(IFS='|'; printf '%s' "${topics[*]}")"
    selection_args=(--regex "^(${explicit_topics_pattern})$|^/(camera|front_camera|imu|odom|odometry|gnss|rtk|gps|slam|body_imu_navigation|lio_odometry|localization)(/|$)|^/(uni_heading|uni_best_nav|sensor_health|localization_info|status|laser_scan|laser_scan_raw)$")
    local exclude_pattern='/(compressed|compressedDepth|theora)(/|$)|/_action/'
    if [ "${ROSBAG_KEEP_REDUNDANT_CAMERA:-0}" != "1" ]; then
      # 去掉 4 路离线可重建/冗余的 D435i 大流量话题（省磁盘与内存）
      exclude_pattern="${exclude_pattern}|^/camera/(depth/color/points|infra1/image_rect_raw|infra2/image_rect_raw|depth/image_rect_raw)$"
    fi
    selection_args+=(--exclude "${exclude_pattern}")
  fi
  setsid ros2 bag record \
    "${storage_args[@]}" \
    -o "${bag_dir}" \
    "${selection_args[@]}" \
    >"${LOG_FILE}" 2>&1 < /dev/null &
  local pid=$!
  printf '%s\n' "${pid}" >"${PID_FILE}"
  {
    printf 'BAG_DIR=%q\n' "${bag_dir}"
    printf 'METRICS_DIR=%q\n' "${bag_dir}/system_metrics"
    printf 'STARTED_AT_UNIX=%q\n' "$(date +%s)"
    printf 'STOPPED_AT_UNIX=0\n'
  } >"${SESSION_FILE}"
  sleep 2
  if ! is_running; then
    echo "ERROR: rosbag recorder exited; see ${LOG_FILE}" >&2
    tail -n 40 "${LOG_FILE}" >&2 || true
    exit 1
  fi
  start_resource_metrics
  start_quota_monitor "${pid}"
  print_status
}

stop_recording() {
  load_session
  if is_running; then
    local pid
    pid="$(cat "${PID_FILE}")"
    # SIGINT is the graceful path and is what closes an mcap file properly: the
    # writer appends the summary section on shutdown, and a bag without it needs
    # `mcap recover` before it can be read. The SIGTERM below is the 30-second
    # escape hatch and does leave such a file, where sqlite3 would only have lost
    # its last transaction. The timeout is generous enough that reaching it means
    # something is already wrong, so it is left as is rather than made longer.
    kill -INT -- "-${pid}" 2>/dev/null || kill -INT "${pid}" 2>/dev/null || true
    for _ in $(seq 1 30); do
      kill -0 "${pid}" 2>/dev/null || break
      sleep 1
    done
    if kill -0 "${pid}" 2>/dev/null; then
      echo "WARNING: recorder ignored SIGINT for 30s; SIGTERM may truncate ${BAG_DIR}" >&2
      kill -TERM -- "-${pid}" 2>/dev/null || true
    fi
  fi
  # Do not claim a clean recording until rosbag has flushed metadata and exited.
  if is_running; then
    echo "ERROR: recorder is still stopping; retain PID for the next status/stop" >&2
    return 1
  fi
  if [ -n "${BAG_DIR}" ] && [ -f "${BAG_DIR}/metadata.yaml" ]; then
    set +u
    source /opt/ros/humble/setup.bash
    source "${PROJECT_DIR}/install/setup.bash"
    set -u
    if ! python3 "${RECORDING_MANIFEST_TOOL}" "${BAG_DIR}" >>"${LOG_FILE}" 2>&1; then
      echo "ERROR: recording integrity report failed; see ${LOG_FILE}" >&2
      return 1
    fi
  fi
  stop_pid_file "${QUOTA_PID_FILE}" TERM
  stop_resource_metrics
  rm -f "${PID_FILE}"
  if [ "${STARTED_AT_UNIX:-0}" -gt 0 ] 2>/dev/null; then
    {
      printf 'BAG_DIR=%q\n' "${BAG_DIR}"
      printf 'METRICS_DIR=%q\n' "${METRICS_DIR:-${BAG_DIR}/system_metrics}"
      printf 'STARTED_AT_UNIX=%q\n' "${STARTED_AT_UNIX}"
      printf 'STOPPED_AT_UNIX=%q\n' "$(date +%s)"
    } >"${SESSION_FILE}"
  fi
  if [ "${PRUNE_AFTER_STOP}" = "1" ]; then
    if ! run_prune apply --skip-maps >"${RETENTION_REPORT}" 2>>"${LOG_FILE}"; then
      echo "WARNING: post-recording retention failed; see ${LOG_FILE}" >&2
    fi
  fi
  print_status
}

case "${1:-status}" in
  start) start_recording "${2:-mapping}" ;;
  stop) stop_recording ;;
  status) print_status ;;
  # Dry run unless --apply is passed, so this is safe to poll for reporting.
  # Remaining arguments go straight to the retention tool (--skip-maps,
  # --bag-max-total-gib, ...).
  prune)
    shift
    if [ "${1:-}" = "--apply" ]; then
      shift
      run_prune apply "$@"
    else
      run_prune dry "$@"
    fi
    ;;
  *) echo "Usage: $0 {start [label]|stop|status|prune [--apply] [tool args...]}" >&2; exit 2 ;;
esac
