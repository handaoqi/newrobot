#!/bin/bash
# body_imu_rec.sh start|stop|status
# 连续采集 3588 本体 IMU（eCAL attitude_data）。
# 关键：单个 ecal_mon_cli 进程跑满全程（-c 给足），不分块，否则块间有秒级空洞。
# 前提：必须处于 normal 模式（运动栈在跑）；充电冷却时 attention_data 主题不存在。
set +u

REMOTE_START=/tmp/body_imu_rec_start.sh
PIDF=/tmp/body_imu_rec.pid
INFO=/tmp/body_imu_rec.info
CSVDIR=/home/dogrobot/runtime/nx-edge/data/body_imu
ER=/home/dogrobot/runtime/nx-edge/releases/6d939f6a33ba/edge-agent

remote_start() {
cat > /tmp/_start_body_imu.sh <<'EOS'
#!/bin/bash
pkill -f "[e]cal_mon_cli --proto attitude_data" 2>/dev/null
sleep 0.5
OUT=/tmp/body_imu_$(date +%Y%m%d_%H%M%S).log
setsid nohup ecal_mon_cli --proto attitude_data -c 8000000 --pause 0 > "$OUT" 2>&1 < /dev/null &
echo "$OUT" > /tmp/body_imu_current_path
sleep 2
echo "frames=$(grep -c '^timestamp:' "$OUT" 2>/dev/null)"
EOS
ssh -o BatchMode=yes -o ConnectTimeout=6 3588 'cat > /tmp/_start_body_imu.sh' < /tmp/_start_body_imu.sh
ssh -o BatchMode=yes -o ConnectTimeout=6 3588 'bash /tmp/_start_body_imu.sh'
}

case "${1:-status}" in
  start)
    mode=$(python3 -c "import json;print(json.load(open('/home/dogrobot/runtime/nx-edge/data/edge-agent/power_mode.json'))['mode'])" 2>/dev/null)
    if [ "$mode" != "normal" ]; then
      echo "ERROR: 当前 mode=$mode，充电冷却时 attitude_data 不存在，先 charge.stop"
      exit 1
    fi
    echo "启动本体 IMU 连续采样..."
    remote_start
    ;;
  stop)
    ssh -o BatchMode=yes -o ConnectTimeout=6 3588 'pkill -f "[e]cal_mon_cli --proto attitude_data"; sleep 1; echo "  remote stopped"'
    mkdir -p "$CSVDIR"
    LOG=$(ssh -o BatchMode=yes -o ConnectTimeout=6 3588 'cat /tmp/body_imu_current_path' 2>/dev/null)
    [ -z "$LOG" ] && { echo "找不到远端日志路径"; exit 1; }
    BASE=$(basename "$LOG" .log)
    ssh -o BatchMode=yes -o ConnectTimeout=8 3588 "cat $LOG" > "/tmp/$BASE.log"
    echo "  已拉回 $(du -h /tmp/$BASE.log | cut -f1)"
    python3 - "$BASE" <<'PY'
import csv, re, sys
base = sys.argv[1]
raw = "/tmp/%s.log" % base
out = "/home/dogrobot/runtime/nx-edge/data/body_imu/%s.csv" % base
rows, ts_prev = [], None
cur = None; vals = {}; t = None
def push():
    global t, vals
    if t is not None and 'gyro' in vals and 'acc' in vals:
        g, a = vals['gyro'], vals['acc']
        rows.append((t, g.get('x',0), g.get('y',0), g.get('z',0),
                     a.get('x',0), a.get('y',0), a.get('z',0)))
    vals.clear()
for line in open(raw, errors='ignore'):
    s = line.strip()
    if s.startswith('timestamp:'):
        push(); t = int(s.split(':',1)[1])
    elif s in ('acc {', 'gyro {', 'q {'):
        cur = s.split()[0]; vals.setdefault(cur, {})
    elif s == '}':
        cur = None
    elif cur and ':' in s:
        k, v = s.split(':',1)
        try: vals[cur][k.strip()] = float(v)
        except ValueError: pass
push()
with open(out, 'w', newline='') as f:
    w = csv.writer(f)
    w.writerow(['t_ns','gx','gy','gz','ax','ay','az'])
    for r in rows:
        w.writerow(r)
if len(rows) < 10:
    print("  采样帧数不足: %d（主题不在或进程没起来）" % len(rows)); sys.exit(1)
span = (rows[-1][0]-rows[0][0])/1e9
gaps = [(rows[i][0]-rows[i-1][0])/1e6 for i in range(1,len(rows))]
big = [g for g in gaps if g > 20]
print("  帧数 %d，跨度 %.2f s，平均 %.1f Hz" % (len(rows), span, (len(rows)-1)/span))
print("  间隔中位 %.2f ms，最大 %.2f ms" % (sorted(gaps)[len(gaps)//2], max(gaps)))
print("  >20ms 缺口 %d 个，覆盖率 %.2f%%" % (len(big), 100.0*(span-sum(big)/1000.0)/span))
print("  CSV: %s" % out)
PY
    ;;
  status)
    ssh -o BatchMode=yes -o ConnectTimeout=6 3588 'echo -n "  procs="; pgrep -fc "[e]cal_mon_cli --proto attitude_data"; p=$(cat /tmp/body_imu_current_path 2>/dev/null); echo -n "  file=$p"; echo -n "  frames="; grep -c "^timestamp:" "$p" 2>/dev/null' 2>&1
    ;;
  *)
    echo "usage: $0 {start|stop|status}"
    exit 2
    ;;
esac
