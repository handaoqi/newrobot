#!/bin/bash
# imu_walk_diag.sh —— IMU 闭环行走的前置诊断（只读：不发任何速度/姿态指令）
#
# 用法：
#   bash /home/dogrobot/robot/script/robot/imu_walk_diag.sh
#
# 输出六节，对应《IMU闭环行走-现状诊断与实施方案-20261121.md》§7 的待确认项：
#   1 进程与总线   2 SDK 连接（决定两条执行路径）   3 现场桥接版本（决定摇杆映射）
#   4 定位闸门     5 反馈话题频率/内容              6 运控模式与姿态
set +u

source /opt/ros/humble/setup.bash >/dev/null 2>&1
source /home/dogrobot/robot/install/setup.bash >/dev/null 2>&1
export ROS_DOMAIN_ID="${ROS_DOMAIN_ID:-24}"
export RMW_IMPLEMENTATION="${RMW_IMPLEMENTATION:-rmw_zenoh_cpp}"
export ROS_LOG_DIR="${ROS_LOG_DIR:-/tmp/roamerx_ros_logs}"
LOG_DIR="${LOG_DIR:-/tmp/roamerx_nav_logs}"
BRIDGE_SRC=/home/dogrobot/robot/src/navigation/src/robot_navigo/src/vel_cmd_udp_publisher.cpp

PASS=0; WARN=0
ok()   { echo "  [ OK ] $*"; PASS=$((PASS+1)); }
warn() { echo "  [WARN] $*"; WARN=$((WARN+1)); }
bad()  { echo "  [FAIL] $*"; WARN=$((WARN+1)); }

echo "==================== 0. 环境 ===================="
echo "  host=$(hostname)  date=$(date '+%F %T')"
echo "  ROS_DOMAIN_ID=${ROS_DOMAIN_ID}  RMW=${RMW_IMPLEMENTATION}"

echo
echo "==================== 1. 进程 ===================="
for pat in "vel_cmd_udp_pub" "mode_status_pub" "localization_node" "ecal2ros"; do
  n=$(pgrep -fc "[${pat:0:1}]${pat:1}" 2>/dev/null || true)
  [ -z "$n" ] && n=0
  if [ "$n" -gt 0 ]; then ok "$pat 进程 $n 个"; else warn "$pat 进程未运行"; fi
done
echo "  edge-agent: $(systemctl is-active roamerx-edge-agent 2>/dev/null || echo unknown)"

echo
echo "==================== 2. SDK 连接（关键：决定走 move() 还是虚拟摇杆） ===================="
# 注意：速度桥是 systemd 单元 roamerx-teleop-bridge.service（不是 nav launch 起的），
# 且开机早期系统时钟是 1970，--since 会过滤掉真实日志 → 这里不带时间过滤。
SDK_LOG=$(sudo -n journalctl -u roamerx-teleop-bridge -n 400 --no-pager 2>/dev/null)
if [ -z "$SDK_LOG" ]; then
  SDK_LOG=$(sudo -n journalctl -u 'roamerx-teleop-bridge*' --no-pager 2>/dev/null | tail -400)
fi
SDK_LINE=$(echo "$SDK_LOG" | grep -a "SDK checkConnect" | tail -1)
if [ -n "$SDK_LINE" ]; then
  echo "$SDK_LINE" | sed 's/^/  /' | cut -c1-170
  if echo "$SDK_LINE" | grep -q "true"; then
    ok "SDK 直连成功 → /cmd_vel 走 HighLevel.move(vx,vy,w)，单位 m/s、rad/s"
  else
    warn "SDK 直连失败 → /cmd_vel 落到虚拟摇杆路径（受 min stick / 量程映射影响）"
  fi
else
  warn "桥接日志里没有 'SDK checkConnect'（服务未运行？）"
fi
echo "$SDK_LOG" | grep -aE "Native SDK is unavailable|bind|model is empty|vendor remote protocol|cmd_vel is held at zero" | tail -6 | sed 's/^/  /' | cut -c1-170
echo "  服务状态: $(systemctl is-active roamerx-teleop-bridge 2>/dev/null)  启动于: $(systemctl show -p ActiveEnterTimestamp --value roamerx-teleop-bridge 2>/dev/null)"

echo
echo "==================== 3. 现场桥接版本（决定摇杆映射） ===================="
if [ -f "$BRIDGE_SRC" ]; then
  echo "  源码：$BRIDGE_SRC"
  grep -nE 'declare_parameter\("sdk_max_(vx|vy|yaw_rate)"|kNavStick|lift_to_min' "$BRIDGE_SRC" 2>/dev/null | head -8 | sed 's/^/    /'
  if grep -q "kNavStick" "$BRIDGE_SRC" 2>/dev/null; then
    ok "已含 main 的标定摇杆映射（摇杆 0.45 ↔ 0.30 m/s）"
  else
    warn "现场是旧映射（sdk_max_vx=0.5 + 无条件抬到 min stick 0.55）→ 小速度指令会被抬成同一档"
  fi
else
  warn "找不到桥接源码 $BRIDGE_SRC"
fi
# 运行中的二进制参数（如果服务带 --ros-args 覆盖）
pgrep -af "vel_cmd_udp_pub" | head -2 | cut -c1-160 | sed 's/^/  进程: /'

echo
echo "==================== 4. 定位闸门（不满足则 /cmd_vel 被直接丢弃） ===================="
LOC=""
if [ -x /home/dogrobot/robot/script/robot/read_localization_status.py ]; then
  LOC=$(timeout 4 /home/dogrobot/robot/script/robot/read_localization_status.py --timeout 2 2>/dev/null)
fi
if [ -z "$LOC" ]; then
  LOC=$(timeout 5 ros2 topic echo /localization_info --once 2>/dev/null | awk '/status:/{print $2; exit}')
fi
echo "  /localization_info.status = ${LOC:-<no data>}"
if [ "${LOC}" = "3" ]; then ok "定位 status=3，桥接允许放行 /cmd_vel"
else warn "定位不是 3（或没数据）→ 桥接会丢弃非零 /cmd_vel，先解决定位再谈闭环"; fi

echo
echo "==================== 5. 反馈话题（3 s 计数 + 内容） ===================="
python3 - <<'PY'
import time
import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy, HistoryPolicy
from nav_msgs.msg import Odometry
from geometry_msgs.msg import Twist
from std_msgs.msg import String, Int32
try:
    from robots_dog_msgs.msg import Localization, HighLevelRobotState
except Exception:
    Localization = None
    HighLevelRobotState = None

WANT = [
    ('/odom/mc_odom', Odometry),
    ('/odom/lio_odom', Odometry),
    ('/odom/localization_odom', Odometry),
    ('/odom/body_imu', Odometry),
    ('/cmd_vel', Twist),
    ('/robot_motion_state', String),
    ('/robot_ctrl_mode', Int32),
]
if Localization is not None:
    WANT.append(('/localization_info', Localization))
if HighLevelRobotState is not None:
    WANT.append(('/highlevel_robotstate', HighLevelRobotState))

rel = QoSProfile(reliability=ReliabilityPolicy.RELIABLE,
                 history=HistoryPolicy.KEEP_LAST, depth=20)
best = QoSProfile(reliability=ReliabilityPolicy.BEST_EFFORT,
                  history=HistoryPolicy.KEEP_LAST, depth=20)

class P(Node):
    """同一话题各挂 reliable / best_effort 一条，计数分开，报告取最大值。
    这样既兼容两种 QoS，又不会把帧数重复计成两倍。"""
    def __init__(self):
        super().__init__('imu_walk_diag')
        self.cnt = {}
        self.last = {}
        for topic, typ in WANT:
            for tag, qos in (('rel', rel), ('best', best)):
                key = (topic, tag)
                self.cnt[key] = 0
                try:
                    self.create_subscription(typ, topic,
                                             (lambda m, k=key: self.bump(k, m)), qos)
                except Exception:
                    pass
    def bump(self, key, m):
        self.cnt[key] = self.cnt.get(key, 0) + 1
        self.last[key[0]] = m

rclpy.init()
n = P()
t0 = time.time()
while time.time() - t0 < 3.0:
    rclpy.spin_once(n, timeout_sec=0.1)
print('  %-26s %s' % ('topic', 'frames/3s'))
for topic, _ in WANT:
    c = max(n.cnt.get((topic, 'rel'), 0), n.cnt.get((topic, 'best'), 0))
    flag = '' if c > 0 else '   <-- 无数据（QoS 或未发布）'
    print('  %-26s %3d%s' % (topic, c, flag))

def yaw_of(q):
    import math
    return math.atan2(2*(q.w*q.z + q.x*q.y), 1 - 2*(q.y*q.y + q.z*q.z))

for t in ('/odom/mc_odom', '/odom/lio_odom', '/odom/body_imu'):
    m = n.last.get(t)
    if isinstance(m, Odometry):
        import math
        q = m.pose.pose.orientation
        print('  %-18s yaw=%+7.2f deg  pos=(%+.2f,%+.2f)  twist=(%+.3f,%+.3f,w=%+.3f)'
              % (t, math.degrees(yaw_of(q)), m.pose.pose.position.x, m.pose.pose.position.y,
                 m.twist.twist.linear.x, m.twist.twist.linear.y, m.twist.twist.angular.z))
m = n.last.get('/highlevel_robotstate')
if m is not None:
    print('  /highlevel_robotstate  rpy=(%.3f,%.3f,%.3f) vel=(%.3f,%.3f,%.3f) gyro=(%.3f,%.3f,%.3f)'
          % (m.rpy.x, m.rpy.y, m.rpy.z, m.vel.x, m.vel.y, m.vel.z,
             m.gyro.x, m.gyro.y, m.gyro.z))
m = n.last.get('/robot_motion_state')
if m is not None:
    print('  /robot_motion_state = %s' % m.data)
m = n.last.get('/robot_ctrl_mode')
if m is not None:
    print('  /robot_ctrl_mode    = %s' % m.data)
rclpy.shutdown()
PY

echo
echo "==================== 6. 运控模式与姿态（3588） ===================="
timeout 8 ssh -o BatchMode=yes -o ConnectTimeout=5 3588 \
  'timeout 3 ecal_mon_cli --proto app_state -c 1 2>/dev/null | grep -E "cur_ctrl_mode|cur_motion_mode"; timeout 3 ecal_mon_cli --proto app_state -c 1 2>/dev/null | grep -A1 "^position:" | tail -2' \
  2>&1 | sed 's/^/  /'

echo
echo "==================== 小结 ===================="
echo "  通过 $PASS 项，需确认 $WARN 项"
echo "  下一步："
echo "    · 若 §2 是 false 且 §3 是旧映射 → 先把摇杆映射换成 main 的 kNavStick（或恢复 SDK 直连），否则闭环分辨率只有'停/0.7 m/s'"
echo "    · 若 §4 不是 3 → 先按 start_navigation_real.sh 修定位，本脚本不解决定位"
echo "    · 以上都 OK → 再做传动标定（速度/航向阶跃，需人看护、前方 3 m 净空），标定通过才允许闭环行走"
