#!/usr/bin/env bash
set -euo pipefail

runtime_root=/home/firefly/dogrobot-runtime
if [[ $EUID -ne 0 ]]; then
  echo "Run this installer as root."
  exit 1
fi
test -r "$runtime_root/scripts/configure-radio-coexistence.py"
install -d /etc/systemd/system/hostapd.service.d
install -m 0644 "$runtime_root/install/bluetooth/hostapd-radio-coexistence.conf" \
  /etc/systemd/system/hostapd.service.d/30-roamerx-radio-coexistence.conf
systemctl daemon-reload
echo "Installed AP profile hook. Apply a country/channel profile separately over the wired management link."
