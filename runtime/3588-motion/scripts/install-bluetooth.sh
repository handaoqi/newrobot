#!/usr/bin/env bash
set -euo pipefail

kernel_release=$(uname -r)
expected_kernel=5.10.160-rt78-preempt
module_dir=${1:-/home/firefly/dogrobot-runtime/install/bluetooth/$expected_kernel}
load_config="$(dirname "$module_dir")/modules-load.conf"

if [[ $EUID -ne 0 ]]; then
  echo "Run this installer as root." >&2
  exit 1
fi
if [[ $kernel_release != "$expected_kernel" ]]; then
  echo "These modules require kernel $expected_kernel; found $kernel_release." >&2
  exit 1
fi

expected_vermagic=$(modinfo -F vermagic rtk_btusb)
for module in btintel btusb; do
  module_path="$module_dir/$module.ko"
  test -r "$module_path"
  if [[ $(modinfo -F vermagic "$module_path") != "$expected_vermagic" ]]; then
    echo "Kernel module version mismatch: $module_path" >&2
    exit 1
  fi
done
test -r "$load_config"

install_dir="/lib/modules/$kernel_release/updates/roamerx-bluetooth"
install -d -m 0755 "$install_dir"
install -m 0644 "$module_dir/btintel.ko" "$module_dir/btusb.ko" "$install_dir/"
depmod -a "$kernel_release"
install -m 0644 "$load_config" /etc/modules-load.d/roamerx-mt7663.conf
modprobe btusb
rfkill unblock bluetooth
systemctl enable --now bluetooth.service
bluetoothctl show
