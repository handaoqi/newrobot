#!/usr/bin/env bash
# Own the hand-off between the vendor pile helper and arc_platform. Both use
# /dev/ttyUSB0, so this script is the only supported way to switch modes.
set -euo pipefail

ACTION="${1:-}"
SERVICE="${CHARGE_PILE_SERVICE:-roamerx-charge-pile.service}"
STATE_FILE="${CHARGE_PILE_STATE_FILE:-/var/lib/roamerx-charge-pile/state}"
BIN_DIR="${CHARGE_PILE_BIN_DIR:-/home/firefly/charge_pile_v1.0.3b/charge_pile_xg_lib_v1.0.3b/dog_send_three_states}"
LOCK_FILE="${CHARGE_PILE_LOCK_FILE:-/run/roamerx-charge-pile.lock}"
UART="${CHARGE_PILE_UART:-/dev/ttyUSB0}"
STATUS_FILE="${CHARGE_PILE_STATUS_FILE:-/run/roamerx-charge-pile/legacy-status.txt}"
MODULE_FILE="${CHARGE_PILE_MODULE_FILE:-/run/roamerx-charge-pile/module}"
RETURN_LOG="${CHARGE_PILE_RETURN_LOG:-/run/roamerx-charge-pile/return.log}"
MODE_GPIO="${CHARGE_PILE_MODE_GPIO:-/sys/class/gpio/gpio63/value}"
HEALTH_SECONDS="${CHARGE_PILE_HEALTH_SECONDS:-4}"
READY_TIMEOUT="${CHARGE_PILE_READY_TIMEOUT:-12}"
RETURN_SECONDS="${CHARGE_PILE_RETURN_SECONDS:-12}"

exec 9>"${LOCK_FILE}"
flock -x 9

legacy_pattern='[d]og_(lying_down|returning|status_unknown)'

wait_uart_free() {
  local deadline=$((SECONDS + 8))
  while sudo lsof -t "${UART}" >/dev/null 2>&1; do
    if (( SECONDS >= deadline )); then
      echo "charge UART is still busy: $(sudo lsof -n "${UART}" 2>/dev/null | tail -n +2)" >&2
      return 1
    fi
    sleep 0.2
  done
}

wait_uart_owner() {
  local pattern="$1"
  local deadline=$((SECONDS + READY_TIMEOUT))
  local owner="" stable_owner="" stable_since=0
  while true; do
    owner="$(sudo lsof -t "${UART}" 2>/dev/null || true)"
    if [[ "${owner}" =~ ^[0-9]+$ ]] \
      && ps -p "${owner}" -o args= 2>/dev/null | grep -Eq "${pattern}" \
      && [[ -r "${MODE_GPIO}" && "$(<"${MODE_GPIO}")" == 1 ]]; then
      if [[ "${owner}" != "${stable_owner}" ]]; then
        stable_owner="${owner}"
        stable_since=${SECONDS}
      elif (( SECONDS - stable_since >= HEALTH_SECONDS )); then
        return 0
      fi
    else
      stable_owner=""
    fi
    if (( SECONDS >= deadline )); then
      echo "UART owner ${pattern} did not remain healthy; found: $(uart_owner_commands)" >&2
      return 1
    fi
    sleep 0.25
  done
}

uart_owner_commands() {
  local pid
  while read -r pid; do
    [ -n "${pid}" ] && ps -p "${pid}" -o args= 2>/dev/null || true
  done < <(sudo lsof -t "${UART}" 2>/dev/null || true)
}

stop_all_owners() {
  sudo systemctl stop "${SERVICE}" 2>/dev/null || true
  sudo pkill -TERM -f "${legacy_pattern}" 2>/dev/null || true
  robot-launch stop arc_platform >/dev/null 2>&1 || true
  sleep 0.5
  sudo pkill -KILL -f "${legacy_pattern}" 2>/dev/null || true
  wait_uart_free
}

restore_data_mode() {
  printf '1\n' | sudo tee "${MODE_GPIO}" >/dev/null
}

start_arc() {
  if robot-launch egg arc_platform 2>/dev/null | grep -qi 'running' \
    && [[ -r "${MODE_GPIO}" && "$(<"${MODE_GPIO}")" == 1 ]] \
    && wait_uart_owner 'arc_platform'; then
    return 0
  fi
  stop_all_owners
  restore_data_mode
  sleep 1
  robot-launch start arc_platform >/dev/null
  local deadline=$((SECONDS + 12))
  while ! robot-launch egg arc_platform 2>/dev/null | grep -qi 'running'; do
    if (( SECONDS >= deadline )); then
      robot-launch egg arc_platform 2>/dev/null || true
      echo "arc_platform did not start" >&2
      return 1
    fi
    sleep 0.5
  done
  if ! wait_uart_owner 'arc_platform'; then
    robot-launch stop arc_platform >/dev/null 2>&1 || true
    tail -n 12 /userdata/log/robot_launch_log/arc_platform.stderr >&2 || true
    return 1
  fi
}

start_legacy() {
  local state="$1"
  local owner_pattern='dog_lying_down'
  [[ "${state}" == unknown ]] && owner_pattern='dog_status_unknown'
  if [[ -r "${STATE_FILE}" && "$(<"${STATE_FILE}")" == "${state}" ]] \
    && systemctl is-active --quiet "${SERVICE}" \
    && wait_uart_owner "${owner_pattern}"; then
    return 0
  fi
  stop_all_owners
  printf '%s\n' "${state}" | sudo tee "${STATE_FILE}" >/dev/null
  sudo install -d -m 0755 "$(dirname "${MODULE_FILE}")"
  printf '%s\n' "${state}" | sudo tee "${MODULE_FILE}" >/dev/null
  sudo systemctl start "${SERVICE}"
  local deadline=$((SECONDS + 8))
  while ! pgrep -f "${legacy_pattern}" >/dev/null; do
    if (( SECONDS >= deadline )); then
      sudo journalctl -u "${SERVICE}" -n 30 --no-pager >&2 || true
      echo "legacy charge helper did not start" >&2
      return 1
    fi
    sleep 0.25
  done
  if ! wait_uart_owner "${owner_pattern}"; then
    sudo journalctl -u "${SERVICE}" -n 15 --no-pager >&2 || true
    stop_all_owners
    return 1
  fi
}

legacy_status_without_preempting_arc() {
  # ARC owns the shared UART in normal mode. Status reads never hand it off.
  if robot-launch egg arc_platform 2>/dev/null | grep -qi 'running'; then
    return 0
  fi
  return 1
}

case "${ACTION}" in
  arc)
    trap restore_data_mode EXIT
    start_arc
    ;;
  legacy-lying)
    trap restore_data_mode EXIT
    start_legacy lying
    ;;
  legacy-unknown)
    trap restore_data_mode EXIT
    start_legacy unknown
    ;;
  legacy-status)
    if legacy_status_without_preempting_arc; then
      exit 0
    fi
    # Telemetry must not start helpers or reset a failed ARC controller.
    if systemctl is-active --quiet "${SERVICE}"; then
      sudo journalctl -u "${SERVICE}" -n 40 --no-pager | grep -E 'connected=|charge pin=' | tail -n 4 || true
    fi
    ;;
  legacy-return)
    trap restore_data_mode EXIT
    stop_all_owners
    restore_data_mode
    sleep 1
    sudo install -d -m 0755 "$(dirname "${MODULE_FILE}")"
    printf 'return\n' | sudo tee "${MODULE_FILE}" >/dev/null
    sudo install -d -m 0755 "$(dirname "${RETURN_LOG}")"
    return_status=0
    (umask 077; sudo timeout --signal=TERM --kill-after=2 "${RETURN_SECONDS}" "${BIN_DIR}/dog_returning" \
      >"${RETURN_LOG}" 2>&1) || return_status=$?
    sudo pkill -KILL -f '[d]og_returning' 2>/dev/null || true
    wait_uart_free
    # This helper normally loops until timeout. A timeout is usable only after
    # serial initialization and a live pile heartbeat; BMS confirmation follows.
    if (( return_status != 0 && return_status != 124 )) \
      || ! grep -q 'AT+MAC? returned OK=' "${RETURN_LOG}" \
      || ! grep -q '^connected=yes' "${RETURN_LOG}"; then
      echo "charge return failed (exit ${return_status}); no confirmed protocol progress" >&2
      tail -n 20 "${RETURN_LOG}" >&2
      exit 1
    fi
    start_arc
    ;;
  *)
    echo "usage: $0 {arc|legacy-lying|legacy-unknown|legacy-status|legacy-return}" >&2
    exit 2
    ;;
esac
