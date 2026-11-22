#!/bin/bash
# net_guard.sh —— 网络自愈看门狗
#
# 背景：5G 模组会"报在线但数据不通"（运营商释放数据承载后，狗还留着旧 IP），
#       quectel-CM 只看 AT 状态、不会重拨；revtunnel 只会重试，网络不通时白转。
#       本脚本按"真实的公网连通性"判断，并分三级自愈。
#
# 用法：
#   net_guard.sh dry-run   只判断、只记录，不执行任何动作（默认建议先这样跑）
#   net_guard.sh run       真正执行自愈动作
#
# 建议 cron（每 2 分钟）：
#   */2 * * * * /home/dogrobot/bin/net_guard.sh run >> /home/dogrobot/.net_guard.log 2>&1
#
# 三级动作（按失败次数升级）：
#   连续 3 次（约 6 分钟）不通 → 重启拨号 quectel-CM
#   连续 5 次（约 10 分钟）不通 → 重启 NetworkManager（重新 DHCP）
#   连续 10 次（约 20 分钟）不通 → 重启整机（最后手段）
set +u
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

MODE="${1:-dry-run}"
STATE=/home/dogrobot/.net_guard.state
REVTUNNEL=/home/dogrobot/bin/revtunnel.sh
DIALER_PID_PAT="quectel-CM"

log() { echo "$(date '+%F %T') [$MODE] $*"; }

read_fail() { [ -f "$STATE" ] && cat "$STATE" 2>/dev/null || echo 0; }
write_fail() { echo "$1" > "$STATE"; }

check_internet() {
    # 任意一个能通就算有网（避免单个目标被墙/抖动）
    for ip in 223.5.5.5 119.29.29.29 1.1.1.1; do
        if ping -c 1 -W 2 "$ip" >/dev/null 2>&1; then
            return 0
        fi
    done
    return 1
}

uplink_info() {
    ip route 2>/dev/null | awk '/^default/ {print "default via", $3, "dev", $5; exit}'
    ip -br addr 2>/dev/null | grep -E "^enx020c29a39b6d" | head -1
}

ensure_tunnel() {
    local forward="9000:127.0.0.1:22"
    if [ -f /etc/roamerx/ssh-source-enabled ]; then
        forward="19000:127.0.0.1:19022"
    fi
    # 隧道守护循环
    if ! pgrep -f "revtunnel.sh" >/dev/null 2>&1; then
        log "revtunnel 不在，重新拉起"
        [ "$MODE" = "run" ] && setsid nohup "$REVTUNNEL" >/dev/null 2>&1 &
        return
    fi
    # 隧道 ssh 子进程
    if ! pgrep -f -- "-R $forward" >/dev/null 2>&1; then
        log "隧道 ssh 不在，重启守护循环"
        if [ "$MODE" = "run" ]; then
            pkill -f "revtunnel.sh" 2>/dev/null
            sleep 1
            setsid nohup "$REVTUNNEL" >/dev/null 2>&1 &
        fi
    fi
}

redial() {
    log "动作1：重启 5G 拨号（quectel-CM）"
    if [ "$MODE" != "run" ]; then log "  dry-run：跳过"; return; fi
    pkill -f "$DIALER_PID_PAT" 2>/dev/null
    sleep 2
    setsid nohup /sbin/quectel-CM -s cmnet >/home/dogrobot/.quectel-cm.log 2>&1 &
    sleep 25
    if check_internet; then
        log "  重拨后恢复"
        write_fail 0
        ensure_tunnel
        exit 0
    fi
    log "  重拨后仍不通"
}

restart_nm() {
    log "动作2：重启 NetworkManager（重新 DHCP）"
    if [ "$MODE" != "run" ]; then log "  dry-run：跳过"; return; fi
    sudo -n systemctl restart NetworkManager 2>/dev/null || systemctl restart NetworkManager 2>/dev/null
    sleep 20
    if check_internet; then
        log "  NM 重启后恢复"
        write_fail 0
        ensure_tunnel
        exit 0
    fi
    log "  NM 重启后仍不通"
}

reboot_last() {
    log "动作3：连续 20 分钟无外网，重启整机"
    if [ "$MODE" != "run" ]; then log "  dry-run：跳过"; return; fi
    sync
    sudo -n reboot 2>/dev/null || reboot 2>/dev/null
}

# ---------- 主流程 ----------
FAIL=$(read_fail)

if check_internet; then
    if [ "$FAIL" != "0" ]; then log "网络恢复（此前连续失败 $FAIL 次）"; fi
    write_fail 0
    ensure_tunnel
    exit 0
fi

FAIL=$((FAIL + 1))
write_fail "$FAIL"
log "公网不通（连续 $FAIL 次） $(uplink_info | tr '\n' ' ')"

case "$FAIL" in
    3) redial ;;
    5) restart_nm ;;
    10) reboot_last ;;
    *) : ;;
esac

exit 1
