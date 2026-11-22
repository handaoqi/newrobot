#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-}"
if [[ "$ACTION" != activate && "$ACTION" != rollback ]]; then
  echo "Usage: sudo bash $0 activate|rollback" >&2
  exit 2
fi
TUNNEL_USER="${ROAMERX_TUNNEL_USER:-dogrobot}"
TUNNEL_HOME="$(getent passwd "$TUNNEL_USER" | cut -d: -f6)"
CLOUD_HOST="${ROAMERX_CLOUD_HOST:-cloud}"
MARKER=/etc/roamerx/ssh-source-enabled

cloud() { sudo -H -u "$TUNNEL_USER" ssh -o BatchMode=yes -o ConnectTimeout=10 "$CLOUD_HOST" "$@"; }

mapfile -t tunnel_pids < <(pgrep -u "$TUNNEL_USER" -f '^ssh -N .* -R (9000:127[.]0[.]0[.]1:22|19000:127[.]0[.]0[.]1:19022) cloud$' || true)
if ((${#tunnel_pids[@]} == 0)); then
  echo "No managed tunnel child found; start $TUNNEL_HOME/bin/revtunnel.sh as $TUNNEL_USER." >&2
  exit 1
fi
supervisor_pids=()
for pid in "${tunnel_pids[@]}"; do
  supervisor="$(ps -o ppid= -p "$pid" | tr -d ' ')"
  command="$(tr '\0' ' ' < "/proc/$supervisor/cmdline")"
  if [[ "$command" != *"$TUNNEL_HOME/bin/revtunnel.sh"* ]]; then
    echo "Tunnel $pid is not owned by the managed supervisor." >&2
    exit 1
  fi
  supervisor_pids+=("$supervisor")
done

if [[ "$ACTION" == activate ]]; then
  systemctl is-active --quiet roamerx-ssh-source.service
  cloud 'systemctl cat roamerx-ssh-source.service >/dev/null'
  install -d -m 0755 /etc/roamerx
  touch "$MARKER"
else
  cloud 'systemctl stop roamerx-ssh-source.service; rm -f /etc/roamerx/ssh-source-webterm.env; systemctl restart roamerx-webterm.service'
  rm -f "$MARKER"
fi

# Reload the supervisor too: the pre-upgrade shell still holds its old loop.
systemctl stop roamerx-revtunnel.service 2>/dev/null || true
for pid in "${supervisor_pids[@]}" "${tunnel_pids[@]}"; do
  if kill -0 "$pid" 2>/dev/null; then kill "$pid"; fi
done
for attempt in {1..30}; do
  if sudo -H -u "$TUNNEL_USER" flock -n "$TUNNEL_HOME/.revtunnel.lock" true; then break; fi
  sleep 1
done
systemd-run --unit=roamerx-revtunnel --collect --uid="$TUNNEL_USER" --setenv="HOME=$TUNNEL_HOME" /bin/bash "$TUNNEL_HOME/bin/revtunnel.sh"

PORT=9000
[[ "$ACTION" == activate ]] && PORT=19000
cloud bash -s -- "$PORT" <<'WAIT'
set -euo pipefail
for attempt in {1..30}; do
  if [[ -n "$(ss -lntH "sport = :$1")" ]]; then exit 0; fi
  sleep 1
done
echo "Tunnel listener $1 did not appear; run switch-ssh-source.sh rollback to restore the old route." >&2
exit 1
WAIT

if [[ "$ACTION" == activate ]]; then
  cloud bash -s <<'ACTIVATE'
set -euo pipefail
systemctl enable --now roamerx-ssh-source.service
install -d -m 0755 /etc/roamerx
printf 'WEBTERM_SOURCE_PROXY=/usr/local/lib/roamerx/ssh_source.py\n' > /etc/roamerx/ssh-source-webterm.env
systemctl restart roamerx-webterm.service
systemctl is-active roamerx-ssh-source.service roamerx-webterm.service
ACTIVATE
fi
echo "SSH source tracking: $ACTION complete."
