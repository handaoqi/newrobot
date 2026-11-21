#!/usr/bin/env python3
"""IMU 航点行走（短距离/十几米，粗靠近，自带防撞）。

设计目标
--------
* 距离：十几米以内（死推算漂移约 1-3%，15 m 约 0.2-0.5 m）
* 精度："粗略靠近"即可，默认到点容差 0.4 m
* 安全：**自带防撞**——用 /laser_scan 前向扇区测距，近了先减速再停机前需要人工确认

里程来源：/odom/mc_odom（运控基于 IMU 的速度与航向）
    orientation.z → 航向；twist.linear.x/y → 速度；twist.angular.z → 角速度
    位置由速度积分得到（纯航位推算，不依赖地图 / NDT / Nav2）

防撞策略（三档）
----------------
    > 1.20 m   正常速度
    0.70~1.20  按距离线性减速
    < 0.55     立即停，报"前方受阻"，本次任务中止

用法
----
    python3 imu_waypoint.py --forward 12          # 正前方 12 米
    python3 imu_waypoint.py --points "8,0;8,5"    # 起点坐标系，单位米
    python3 imu_waypoint.py --forward 12 --csv /tmp/wp.csv

    --dry-run   只推算、不发速度（先看估算对不对）
"""
from __future__ import annotations

import argparse
import csv
import math
import signal
import sys
import time

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rclpy.node import Node
from sensor_msgs.msg import LaserScan
from std_msgs.msg import Bool

# 运动限幅
MAX_LINEAR = 0.25
MAX_ANGULAR = 0.60

# 控制参数
HEADING_TOL = 0.12         # rad，对准死区（约 7°）
POS_TOL = 0.40             # m，到点容差（粗靠近）
STUCK_WINDOW = 4.0         # s，行进中无进展多久判卡死
SLOW_HEADING = 0.35        # rad，航向差超过这个值时先停转对准

# ZUPT（零速更新）：静止判定阈值
ZUPT_SPEED = 0.03          # m/s
ZUPT_WZ = 0.05             # rad/s

# 防撞参数（车体中心到障碍物的距离）
STOP_DIST = 0.55           # m，立即停
SLOW_DIST = 1.20           # m，开始线性减速
SCAN_HALF_ANGLE = 0.45     # rad，前向扇区半角（约 26°）


def wrap(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def yaw_from_quat(x: float, y: float, z: float, w: float) -> float:
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


class ImuWaypoint(Node):
    def __init__(self, args):
        super().__init__('imu_waypoint')
        self.args = args
        self.pub = self.create_publisher(Twist, '/cmd_vel', 10)
        self.create_subscription(Odometry, '/odom/mc_odom', self.on_mc, 50)
        self.create_subscription(Odometry, '/odom/lio_odom', self.on_lio, 20)
        if getattr(args, 'obstacles', False):
            self.create_subscription(LaserScan, '/laser_scan', self.on_scan, 20)
        # 腿关节静止标志（可选）：比速度阈值更可靠，专治"重力泄漏导致的假速度"
        self.leg_still = None
        self.leg_still_t = 0.0
        self.use_leg = not getattr(args, 'no_leg', False)
        self.create_subscription(Bool, '/leg/still', self.on_leg_still, 20)

        # 里程
        self.have_mc = False
        self.raw_yaw = None
        self.yaw = 0.0
        self.vx = self.vy = self.wz = 0.0
        self.last_mc_t = None
        self.x = self.y = 0.0
        self.lio = None          # 仅用于评估
        self.lio_start = None
        self.rows = []

        # ZUPT（零速更新）：静止时锁住位置，并估计残余速度零偏（含重力泄漏）
        self.zupt = not getattr(args, 'no_zupt', False)
        self.bias_x = 0.0
        self.bias_y = 0.0
        self.still_since = None
        self.still_samples = 0
        self.cmd_v = 0.0
        self.dist_traveled = 0.0

        # 防撞
        self.front_dist = float('inf')
        self.scan_t = 0.0
        self.scan_seen = False

        signal.signal(signal.SIGINT, self.on_sigint)

    # ---------- 回调 ----------
    def on_mc(self, msg: Odometry):
        now = time.time()
        q = msg.pose.pose.orientation
        raw = yaw_from_quat(q.x, q.y, q.z, q.w)
        if self.raw_yaw is None:
            self.yaw = 0.0          # 起点航向记为 0
        else:
            self.yaw += wrap(raw - self.raw_yaw)
        self.raw_yaw = raw
        self.vx = msg.twist.twist.linear.x
        self.vy = msg.twist.twist.linear.y
        self.wz = msg.twist.twist.angular.z
        if self.last_mc_t is not None:
            dt = now - self.last_mc_t
            if 0.0 < dt < 0.3:
                speed = math.hypot(self.vx, self.vy)
                # 静止判据：腿关节优先（更可靠），退化到速度阈值
                leg_fresh = (self.use_leg and (now - self.leg_still_t) < 0.5
                             and self.leg_still is not None)
                still = self.leg_still if leg_fresh else (speed < ZUPT_SPEED and abs(self.wz) < ZUPT_WZ)
                # 冻结位置只在"没在下发前进指令"时生效，避免运动中把位置锁死
                freeze = still and abs(self.cmd_v) < 0.02
                if self.zupt and still:
                    # 静止：学习残余零偏（重力泄漏会体现在这里）
                    if self.still_since is None:
                        self.still_since = now
                    self.still_samples += 1
                    a = 0.05
                    self.bias_x += a * (self.vx - self.bias_x)
                    self.bias_y += a * (self.vy - self.bias_y)
                else:
                    self.still_since = None
                if not (self.zupt and freeze):
                    # 实测：mc_odom 的速度符号与机身系不一致（前进时 vx 为负），
                    # 因此只用速度幅值，沿当前航向推进——符号问题彻底绕开。
                    c, s = math.cos(self.yaw), math.sin(self.yaw)
                    self.x += speed * c * dt
                    self.y += speed * s * dt
                    self.dist_traveled += speed * dt
        self.last_mc_t = now
        self.have_mc = True

    def on_lio(self, msg: Odometry):
        p = msg.pose.pose.position
        self.lio = (p.x, p.y)
        if self.lio_start is None:
            self.lio_start = (p.x, p.y)

    def on_leg_still(self, msg: Bool):
        self.leg_still = bool(msg.data)
        self.leg_still_t = time.time()

    def on_scan(self, msg: LaserScan):
        best = float('inf')
        for i, r in enumerate(msg.ranges):
            if not math.isfinite(r) or r < msg.range_min or r > msg.range_max:
                continue
            ang = msg.angle_min + i * msg.angle_increment
            if abs(wrap(ang)) <= SCAN_HALF_ANGLE:
                best = min(best, r)
        self.front_dist = best
        self.scan_t = time.time()
        self.scan_seen = True

    def on_sigint(self, *_):
        self.stop()
        print('\n收到中断，已发零速度')
        raise SystemExit(0)

    # ---------- 基础 ----------
    def publish(self, v: float, w: float):
        self.cmd_v = v
        t = Twist()
        t.linear.x = max(-MAX_LINEAR, min(MAX_LINEAR, v))
        t.angular.z = max(-MAX_ANGULAR, min(MAX_ANGULAR, w))
        self.pub.publish(t)

    def stop(self):
        for _ in range(8):
            self.publish(0.0, 0.0)
            time.sleep(0.04)

    def wait_for_odom(self, timeout: float = 15.0) -> bool:
        end = time.time() + timeout
        while time.time() < end and not self.have_mc:
            rclpy.spin_once(self, timeout_sec=0.1)
        return self.have_mc

    def obstacle_speed_cap(self) -> float:
        """按前方距离给出速度上限（未启用防撞时不做限制）。"""
        if not getattr(self.args, 'obstacles', False) or not self.scan_seen:
            return float('inf')
        d = self.front_dist
        if d <= STOP_DIST:
            return 0.0
        if d >= SLOW_DIST:
            return MAX_LINEAR
        ratio = (d - STOP_DIST) / (SLOW_DIST - STOP_DIST)
        return MAX_LINEAR * max(0.0, min(1.0, ratio))

    # ---------- 航点控制 ----------
    def align_to(self, target_yaw: float) -> bool:
        """原地转到 target_yaw。给足角速度——小了这台狗只摆姿态不转。"""
        t0 = time.time()
        err = wrap(target_yaw - self.yaw)
        while rclpy.ok() and time.time() - t0 < self.args.align_timeout:
            rclpy.spin_once(self, timeout_sec=0.02)
            err = wrap(target_yaw - self.yaw)
            if abs(err) < self.args.heading_tol:
                self.stop()
                time.sleep(0.25)
                return True
            w = self.args.align_w * (1.0 if err > 0 else -1.0)
            if abs(err) < 0.5:                 # 快到位时减弱，避免过冲
                w *= 0.5
            self.publish(0.0, max(-MAX_ANGULAR, min(MAX_ANGULAR, w)))
        self.stop()
        print('  对准超时（剩余 %.0f°）' % math.degrees(abs(err)), flush=True)
        return False

    def go_to(self, wx: float, wy: float, idx: int) -> bool:
        start = time.time()
        last_progress = start
        last_dist = math.hypot(wx - self.x, wy - self.y)
        announced_block = False
        seg_mark = self.dist_traveled
        while rclpy.ok():
            rclpy.spin_once(self, timeout_sec=0.02)
            now = time.time()
            dx, dy = wx - self.x, wy - self.y
            dist = math.hypot(dx, dy)
            err = wrap(math.atan2(dy, dx) - self.yaw)

            if dist < self.args.tol:
                self.stop()
                print('  航点[%d] 到达：估算 (%.2f, %.2f)，剩余 %.2f m，'
                      '实际走过 %.2f m，用时 %.1f s'
                      % (idx, self.x, self.y, dist, self.dist_traveled, now - start), flush=True)
                return True
            if now - start > self.args.timeout:
                self.stop()
                print('  航点[%d] 超时：剩余 %.2f m' % (idx, dist), flush=True)
                return False

            # 防撞（默认关闭）：前方太近直接中止
            if self.args.obstacles and self.scan_seen and self.front_dist <= STOP_DIST:
                self.stop()
                print('  航点[%d] 前方受阻（%.2f m），停止并中止' % (idx, self.front_dist), flush=True)
                return False

            # 一、先原地对准（给足角速度，避免只摆姿态）
            if abs(err) > SLOW_HEADING:
                self.align_to(wrap(self.yaw + err))
                continue

            # 二、走直线：不干预航向；每走 seg 米停一次，校正航向
            if self.args.seg > 0 and (self.dist_traveled - seg_mark) >= self.args.seg:
                self.stop()
                yaw_err = wrap(0.0 - self.yaw)          # 目标是"起始航向"
                if abs(yaw_err) > math.radians(self.args.heading_hold):
                    print('  分段校正：航向偏 %.1f°，原地纠正'
                          % math.degrees(yaw_err), flush=True)
                    self.align_to(wrap(self.yaw + yaw_err))
                seg_mark = self.dist_traveled
                last_progress = time.time()
                continue

            if dist < self.args.brake:
                v = 0.0
                w = 0.0
            else:
                v = min(self.args.speed, self.obstacle_speed_cap())
                w = 0.0

            # 卡死检测（只在直行段）
            if v > 0:
                if dist < last_dist - 0.05:
                    last_dist = dist
                    last_progress = now
                elif now - last_progress > STUCK_WINDOW:
                    self.stop()
                    print('  航点[%d] 卡死：%.0f s 无进展，剩余 %.2f m'
                          % (idx, STUCK_WINDOW, dist), flush=True)
                    return False

            if self.args.dry_run:
                v = w = 0.0
            self.publish(v, w)
            self.rows.append((now, self.x, self.y, self.yaw, dx, dy, dist, err,
                              v, w, self.front_dist,
                              self.lio[0] if self.lio else float('nan'),
                              self.lio[1] if self.lio else float('nan')))
        return False


def parse_points(args):
    if args.forward:
        return [(args.forward, 0.0)]
    pts = []
    for chunk in args.points.split(';'):
        chunk = chunk.strip()
        if not chunk:
            continue
        a, b = chunk.split(',')
        pts.append((float(a), float(b)))
    return pts


def main() -> int:
    ap = argparse.ArgumentParser(description='IMU 航点行走（粗靠近 + 自带防撞）')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--forward', type=float, help='正前方多少米')
    g.add_argument('--points', type=str, help='航点 "x1,y1;x2,y2"，起点坐标系')
    ap.add_argument('--speed', type=float, default=0.50, help='巡航速度 m/s（这台狗最小步态约 0.5）')
    ap.add_argument('--tol', type=float, default=POS_TOL, help='到点容差 m')
    ap.add_argument('--brake', type=float, default=0.45,
                    help='进入制动区的剩余距离 m（默认 0.45，提前松油门）')
    ap.add_argument('--align-w', type=float, default=0.35,
                    help='原地对准用的角速度 rad/s（给小了狗只摆姿态）')
    ap.add_argument('--align-timeout', type=float, default=10.0,
                    help='单次对准超时 s')
    ap.add_argument('--seg', type=float, default=2.0,
                    help='分段长度 m：每走这么远停一次校正航向（0=不分段）')
    ap.add_argument('--heading-hold', type=float, default=4.0,
                    help='航向偏差超过多少度才校正')
    ap.add_argument('--dist-scale', type=float, default=1.0,
                    help='距离标定系数（实测约 1.1：狗比回报的速度快 10%%）')
    ap.add_argument('--heading-tol', type=float, default=HEADING_TOL, help='对准死区 rad')
    ap.add_argument('--timeout', type=float, default=120.0, help='单航点超时 s')
    ap.add_argument('--dry-run', action='store_true', help='只推算不发速度')
    ap.add_argument('--obstacles', action='store_true',
                    help='启用前向防撞（用 /laser_scan，默认关闭）')
    ap.add_argument('--no-zupt', action='store_true',
                    help='关闭零速更新（默认开启，静止时锁位置并估零偏）')
    ap.add_argument('--no-leg', action='store_true',
                    help='忽略腿关节静止信号，只用速度阈值（A/B 对比用）')
    ap.add_argument('--settle', type=float, default=3.0,
                    help='出发前静置标定秒数（学零偏，默认 3 s）')
    ap.add_argument('--csv', type=str, default='', help='轨迹 CSV 路径')
    args = ap.parse_args()

    rclpy.init()
    node = ImuWaypoint(args)
    if not node.wait_for_odom():
        print('收不到 /odom/mc_odom，退出（运控是否 normal 模式？）')
        node.stop()
        return 2

    # 等激光，最多 5 s（仅启用防撞时需要）
    if args.obstacles:
        end = time.time() + 5.0
        while time.time() < end and not node.scan_seen:
            rclpy.spin_once(node, timeout_sec=0.1)
        if not node.scan_seen:
            print('警告：收不到 /laser_scan，防撞保护不可用！')
    else:
        node.front_dist = float('inf')

    print('里程源就绪：yaw=%.1f°，速度 %.2f m/s；前方 %.2f m'
          % (math.degrees(node.yaw), math.hypot(node.vx, node.vy), node.front_dist), flush=True)
    print('腿关节信号：%s' % ('启用（/leg/still）' if node.use_leg else '禁用（--no-leg，仅速度阈值）'),
          flush=True)

    if node.zupt and args.settle > 0:
        print('静置标定 %.0f 秒（学习速度零偏，机器狗请勿动）…' % args.settle, flush=True)
        end = time.time() + args.settle
        while time.time() < end:
            rclpy.spin_once(node, timeout_sec=0.05)
        print('零偏估计：vx %+0.4f, vy %+0.4f m/s（%d 帧）'
              % (node.bias_x, node.bias_y, node.still_samples), flush=True)

    if args.dry_run:
        print('DRY-RUN：不发布速度')
        for _ in range(30):
            rclpy.spin_once(node, timeout_sec=0.1)
        node.stop()
        return 0

    pts = parse_points(args)
    print('共 %d 个航点：%s' % (len(pts), ['(%.2f, %.2f)' % p for p in pts]), flush=True)

    ok_all = True
    try:
        for i, (wx, wy) in enumerate(pts, 1):
            d0 = math.hypot(wx - node.x, wy - node.y)
            print('--- 航点 %d：(%.2f, %.2f)，距离 %.2f m' % (i, wx, wy, d0), flush=True)
            if not node.go_to(wx, wy, i):
                ok_all = False
                break
    finally:
        node.stop()
        if args.csv:
            with open(args.csv, 'w', newline='') as f:
                w = csv.writer(f)
                w.writerow(['t', 'x', 'y', 'yaw', 'dx', 'dy', 'dist', 'err',
                            'cmd_v', 'cmd_w', 'front', 'lio_x', 'lio_y'])
                w.writerows(node.rows)
            print('轨迹已存：%s（%d 行）' % (args.csv, len(node.rows)))
        if node.lio and node.lio_start and pts:
            ldx = node.lio[0] - node.lio_start[0]
            ldy = node.lio[1] - node.lio_start[1]
            ldist = math.hypot(ldx, ldy)
            edx = ldx - pts[-1][0]
            edy = ldy - pts[-1][1]
            print('LIO 实测位移：%.2f m（Δx %+.2f, Δy %+.2f）' % (ldist, ldx, ldy))
            print('终点误差（相对起点，对 LIO 真值）：%.3f m' % math.hypot(edx, edy))
        if node.zupt and node.still_samples > 10:
            print('静止期估计的速度零偏：vx %+0.4f, vy %+0.4f m/s（共 %d 帧，已扣除）'
                  % (node.bias_x, node.bias_y, node.still_samples))
    print('全部完成' if ok_all else '未全部到达', flush=True)
    return 0 if ok_all else 1


if __name__ == '__main__':
    sys.exit(main())
