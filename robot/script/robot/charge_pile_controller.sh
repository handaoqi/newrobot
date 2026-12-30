#!/usr/bin/env bash
set -euo pipefail

STATE_FILE="${CHARGE_PILE_STATE_FILE:-/var/lib/roamerx-charge-pile/state}"
BIN_DIR="${CHARGE_PILE_BIN_DIR:-/home/firefly/charge_pile_v1.0.3b/charge_pile_xg_lib_v1.0.3b/dog_send_three_states}"
MODE_GPIO="${CHARGE_PILE_MODE_GPIO:-/sys/class/gpio/gpio63/value}"
SETTLE_SECONDS="${CHARGE_PILE_MODE_SETTLE_SECONDS:-1}"
DIAGNOSTICS_DIR="${CHARGE_PILE_DIAGNOSTICS_DIR:-/var/lib/roamerx-charge-pile/diagnostics}"

state="unknown"
if [ -r "${STATE_FILE}" ]; then
  read -r state < "${STATE_FILE}" || true
fi

case "${state}" in
  lying)
    executable="${BIN_DIR}/dog_lying_down"
    ;;
  return)
    executable="${BIN_DIR}/dog_returning"
    ;;
  unknown)
    executable="${BIN_DIR}/dog_status_unknown"
    ;;
  *)
    echo "invalid charge pile state: ${state}" >&2
    exit 2
    ;;
esac

child_pid=""
restore_data_mode() {
  printf '1\n' > "${MODE_GPIO}"
}

record_failure() {
  local status="$1" usb_path file
  (( status == 0 || status == 130 || status == 143 )) && return 0
  mkdir -p "${DIAGNOSTICS_DIR}" 2>/dev/null || return 0
  chmod 700 "${DIAGNOSTICS_DIR}" 2>/dev/null || true
  file="${DIAGNOSTICS_DIR}/failure-$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
  # Capture the failed AT/data state before restoring the mode pin.
  (
    umask 077
    {
      date -u --iso-8601=seconds
      printf 'exit_status=%s\nrequested_state=%s\nhelper=%s\n' "${status}" "${state}" "${executable}"
      printf 'mode_gpio_before_cleanup=%s\n' "$(<"${MODE_GPIO}")"
      usb_path="$(readlink -f /sys/class/tty/ttyUSB0/device 2>/dev/null || true)"
      while [[ "${usb_path}" == /sys/* ]]; do
        if [[ -r "${usb_path}/idVendor" && -r "${usb_path}/idProduct" ]]; then
          printf 'usb_device=%s\nusb_vid=%s\nusb_pid=%s\n' "${usb_path}" "$(<"${usb_path}/idVendor")" "$(<"${usb_path}/idProduct")"
          for attribute in authorized power/control power/runtime_status power/autosuspend_delay_ms; do
            [[ -r "${usb_path}/${attribute}" ]] && printf '%s=%s\n' "${attribute}" "$(<"${usb_path}/${attribute}")"
          done
          break
        fi
        usb_path="${usb_path%/*}"
      done
    } > "${file}"
  ) 2>/dev/null || true
}

cleanup() {
  local status=$?
  trap - EXIT TERM INT
  if [[ -n "${child_pid}" ]] && kill -0 "${child_pid}" 2>/dev/null; then
    kill -TERM "${child_pid}" 2>/dev/null || true
    wait "${child_pid}" 2>/dev/null || true
  fi
  record_failure "${status}"
  # The vendor constructor leaves this pin low when its AT query aborts.
  restore_data_mode || true
  exit "${status}"
}

trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
restore_data_mode
sleep "${SETTLE_SECONDS}"
"${executable}" &
child_pid=$!
wait "${child_pid}"
