#!/usr/bin/env bash
set -euo pipefail

runtime_root=/home/firefly/dogrobot-runtime
assets="$runtime_root/install/bluetooth"
audio_user=firefly
audio_uid=$(id -u "$audio_user")
audio_home=$(getent passwd "$audio_user" | cut -d: -f6)

if [[ $EUID -ne 0 ]]; then
  echo "Run this installer as root." >&2
  exit 1
fi
for package in pulseaudio pulseaudio-module-bluetooth python3-dbus python3-gi rtkit; do
  dpkg-query -W -f='${Status}' "$package" | grep -q 'install ok installed'
done
test -r "$assets/bluetooth_audio.py"
pulse_config_changed=false
cmp -s "$assets/pulse-daemon.conf" "$audio_home/.config/pulse/daemon.conf" || pulse_config_changed=true
install -d -o "$audio_user" -g "$audio_user" -m 0755 "$audio_home/.config/pulse" "$audio_home/.config/systemd/user"
install -o "$audio_user" -g "$audio_user" -m 0644 "$assets/pulse-daemon.conf" "$audio_home/.config/pulse/daemon.conf"
install -o "$audio_user" -g "$audio_user" -m 0644 "$assets/roamerx-bluetooth-audio-reconnect.service" "$assets/roamerx-bluetooth-audio-reconnect.timer" "$audio_home/.config/systemd/user/"
chmod +x "$runtime_root/bin/bluetooth-audio"
loginctl enable-linger "$audio_user"
systemctl enable --now bluetooth.service
systemctl start rtkit-daemon.service
systemctl start "user@$audio_uid.service"
runuser -u "$audio_user" -- env XDG_RUNTIME_DIR="/run/user/$audio_uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$audio_uid/bus" \
  systemctl --user daemon-reload
runuser -u "$audio_user" -- env XDG_RUNTIME_DIR="/run/user/$audio_uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$audio_uid/bus" \
  systemctl --user enable --now pulseaudio.socket pulseaudio.service roamerx-bluetooth-audio-reconnect.timer
if "$pulse_config_changed"; then
  runuser -u "$audio_user" -- env XDG_RUNTIME_DIR="/run/user/$audio_uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$audio_uid/bus" \
    systemctl --user restart pulseaudio.service
fi
