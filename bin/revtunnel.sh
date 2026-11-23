#!/bin/bash
# RoamerX 机器狗 -> 云服务器 反向隧道守护脚本（用户级，无需 sudo）
# 默认转发 9000 -> 22；启用来源追踪后转发 19000 -> 19022，断了自动重连
export PATH=/usr/local/bin:/usr/bin:/bin
LOG="$HOME/.revtunnel.log"
LOCK="$HOME/.revtunnel.lock"

exec 9>"$LOCK"
if ! flock -n 9; then
  echo "$(date '+%F %T') already running, exit" >> "$LOG"
  exit 0
fi

echo "$(date '+%F %T') supervisor start (pid $$)" >> "$LOG"
while true; do
  FORWARD="9000:127.0.0.1:22"
  if [ -f /etc/roamerx/ssh-source-enabled ]; then
    FORWARD="19000:127.0.0.1:19022"
  fi
  ssh -N \
      -o ExitOnForwardFailure=yes \
      -o ServerAliveInterval=30 \
      -o ServerAliveCountMax=3 \
      -o StrictHostKeyChecking=accept-new \
      -o ConnectTimeout=15 \
      -R "$FORWARD" \
      -R "18765:127.0.0.1:8765" \
      cloud >> "$LOG" 2>&1
  echo "$(date '+%F %T') tunnel exited ($?), retry in 10s" >> "$LOG"
  sleep 10
done
