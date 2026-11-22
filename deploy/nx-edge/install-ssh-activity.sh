#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
install -d -m 0755 /usr/local/lib/roamerx
install -m 0644 "$REPO_ROOT/edge-agent/roamerx_edge/ssh_activity.py" /usr/local/lib/roamerx/ssh_activity.py
install -m 0644 "$REPO_ROOT/edge-agent/roamerx_edge/ssh_source.py" /usr/local/lib/roamerx/ssh_source.py
install -m 0644 "$REPO_ROOT/edge-agent/systemd/roamerx-ssh-source.service" /etc/systemd/system/roamerx-ssh-source.service
install -m 0644 "$REPO_ROOT/edge-agent/tools/ssh-activity.bash" /usr/local/lib/roamerx/ssh-activity.bash
install -m 0644 "$REPO_ROOT/edge-agent/systemd/roamerx-ssh-activity.service" /etc/systemd/system/roamerx-ssh-activity.service
if ! grep -qF '/usr/local/lib/roamerx/ssh-activity.bash' /etc/bash.bashrc; then
    cp -p /etc/bash.bashrc "/etc/bash.bashrc.before-roamerx-$(date +%Y%m%d%H%M%S)"
    printf '\n[ ! -r /usr/local/lib/roamerx/ssh-activity.bash ] || . /usr/local/lib/roamerx/ssh-activity.bash\n' >> /etc/bash.bashrc
fi
systemctl daemon-reload
systemctl enable --now roamerx-ssh-activity.service
systemctl enable --now roamerx-ssh-source.service
systemctl restart roamerx-ssh-activity.service roamerx-ssh-source.service
