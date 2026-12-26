#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CLOUD_HOST="${ROAMERX_CLOUD_HOST:-cloud}"
REMOTE_ROOT="${ROAMERX_CLOUD_ROOT:-/opt/roamerx/current}"

cd "$PROJECT_DIR"
VITE_BUILD_TARGET=server npm --prefix frontend run build

ssh "$CLOUD_HOST" bash -s -- "$REMOTE_ROOT" <<'BACKUP'
set -euo pipefail
remote_root="$1"
backup_dir="/opt/roamerx/shared/backups/webterm-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$backup_dir"
for name in roamerx-center.conf roamerx-center-https.conf; do
  cp -a "/etc/nginx/conf.d/$name" "$backup_dir/$name"
done
for file in backend/config/settings.py backend/monitoring/dev_urls.py backend/monitoring/dev_views.py backend/monitoring/models.py backend/monitoring/protocol.py backend/monitoring/mqtt_client.py backend/monitoring/message_handlers.py backend/monitoring/management/commands/run_patrol_scheduler.py backend/requirements.txt frontend/dist/index.html; do
  mkdir -p "$backup_dir/$(dirname "$file")"
  cp -a "$remote_root/$file" "$backup_dir/$file"
done
echo "Web terminal backup: $backup_dir"
/root/miniconda/envs/py310/bin/python -m pip install 'websockets>=12,<13' 'ptyprocess>=0.7,<1'
BACKUP

rsync -aR --exclude='__pycache__/' --exclude='*.pyc' \
  backend/config/settings.py \
  backend/monitoring/dev_urls.py \
  backend/monitoring/dev_views.py \
  backend/monitoring/services/webterm_service.py \
  backend/monitoring/services/ssh_activity_service.py \
  backend/monitoring/ssh_views.py \
  backend/monitoring/models.py \
  backend/monitoring/protocol.py \
  backend/monitoring/mqtt_client.py \
  backend/monitoring/message_handlers.py \
  backend/monitoring/migrations/ \
  backend/monitoring/management/commands/run_patrol_scheduler.py \
  backend/monitoring/management/commands/prune_ssh_activity.py \
  backend/monitoring/webterm.py \
  backend/monitoring/management/commands/run_webterm.py \
  backend/requirements.txt \
  deploy/nginx/roamerx-webterm.conf \
  deploy/systemd/roamerx-webterm.service \
  deploy/systemd/roamerx-webterm@.service \
  deploy/systemd/roamerx-ssh-source.service \
  "$CLOUD_HOST:$REMOTE_ROOT/"

rsync -a "$PROJECT_DIR/../edge-agent/roamerx_edge/ssh_source.py" "$CLOUD_HOST:$REMOTE_ROOT/backend/monitoring/ssh_source_proxy.py"

ssh "$CLOUD_HOST" bash -s -- "$REMOTE_ROOT" <<'INSTALL'
set -euo pipefail
remote_root="$1"
set -a
source /opt/roamerx/shared/center.env
set +a
cd "$remote_root"
/root/miniconda/envs/py310/bin/python backend/manage.py migrate --noinput
install -m 0644 "$remote_root/deploy/systemd/roamerx-webterm.service" /etc/systemd/system/roamerx-webterm.service
install -m 0644 "$remote_root/deploy/systemd/roamerx-webterm@.service" /etc/systemd/system/roamerx-webterm@.service
install -D -m 0644 "$remote_root/backend/monitoring/ssh_source_proxy.py" /usr/local/lib/roamerx/ssh_source.py
install -m 0644 "$remote_root/deploy/systemd/roamerx-ssh-source.service" /etc/systemd/system/roamerx-ssh-source.service
install -D -m 0644 "$remote_root/deploy/nginx/roamerx-webterm.conf" /etc/nginx/snippets/roamerx-webterm.conf
for config in /etc/nginx/conf.d/roamerx-center.conf /etc/nginx/conf.d/roamerx-center-https.conf; do
  if ! grep -q '/etc/nginx/snippets/roamerx-webterm.conf' "$config"; then
    sed -i '\|^[[:space:]]*location /api/ {|i\    include /etc/nginx/snippets/roamerx-webterm.conf;' "$config"
  fi
done
nginx -t
systemctl daemon-reload
if [ -f /etc/roamerx/ssh-source-webterm.env ]; then
  systemctl restart roamerx-ssh-source.service
fi
systemctl enable roamerx-webterm@8770.service
systemctl restart roamerx-webterm@8770.service
systemctl restart roamerx-center-api.service
systemctl restart roamerx-device-worker.service roamerx-patrol-scheduler.service
systemctl reload nginx
systemctl is-active roamerx-webterm@8770.service roamerx-center-api.service
INSTALL

rsync -a --exclude='foxglove/' frontend/dist/ "$CLOUD_HOST:$REMOTE_ROOT/frontend/dist/"
ssh "$CLOUD_HOST" "chmod -R a+rX '$REMOTE_ROOT/frontend/dist'"
echo "Web terminal published: https://39.107.250.69/dashboard/remote-development"
echo "Source tracking is staged. On NX, install the collector, then run: sudo bash deploy/nx-edge/switch-ssh-source.sh activate"
