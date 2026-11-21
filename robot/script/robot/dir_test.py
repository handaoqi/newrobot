#!/usr/bin/env python3
"""方向标定：发一个很小的速度，看狗实际往哪走、以及 mc_odom 报告什么。

每次只走几十厘米，用来确认符号约定。

用法
----
    python3 dir_test.py --vx 0.12 --duration 4     # 前进约 0.5 m
    python3 dir_test.py --vx -0.12 --duration 4    # 后退约 0.5 m
    python3 dir_test.py --wz 0.3 --duration 3      # 原地左转

输出
----
    LIO 实际位移向量与距离
    机身系分解（用 mc 的 yaw）
    mc_odom 期间的 vx / vy / wz
    → 结论：mc 的符号与"实际前进"同号还是反号
"""
from __future__ import annotations

import argparse
import math
import statistics
import time

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rclpy.node import Node


class DirTest(Node):
    def __init__(self, args):
        super().__init__('dir_test')
        self.args = args
        self.pub = self.create_publisher(Twist, '/cmd_vel', 10)
        self.create_subscription(Odometry, '/odom/mc_odom', self.on_mc, 50)
        self.create_subscription(Odometry, '/odom/lio_odom', self.on_lio, 20)
        self.mc_vx, self.mc_vy, self.mc_wz, self.mc_yaw = [], [], [], []
        self.lio_start = None
        self.lio_end = None
        self.yaw_start = None
        self.yaw_end = None

    def on_mc(self, m):
        self.mc_vx.append(m.twist.twist.linear.x)
        self.mc_vy.append(m.twist.twist.linear.y)
        self.mc_wz.append(m.twist.twist.angular.z)
        q = m.pose.pose.orientation
        self.mc_yaw.append(math.atan2(2 * (q.w * q.z + q.x * q.y),
                                      1 - 2 * (q.y * q.y + q.z * q.z)))

    def on_lio(self, m):
        p = m.pose.pose.position
        if self.lio_start is None:
            self.lio_start = (p.x, p.y)
        self.lio_end = (p.x, p.y)
        q = m.pose.pose.orientation
        y = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
        if self.yaw_start is None:
            self.yaw_start = y
        self.yaw_end = y


def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--vx', type=float, default=0.0)
    ap.add_argument('--vy', type=float, default=0.0)
    ap.add_argument('--wz', type=float, default=0.0)
    ap.add_argument('--duration', type=float, default=4.0)
    args = ap.parse_args()

    rclpy.init()
    n = DirTest(args)

    # 预热：收 2 秒数据
    t0 = time.time()
    while time.time() - t0 < 2.0:
        rclpy.spin_once(n, timeout_sec=0.05)
    if n.lio_start is None or not n.mc_vx:
        print('收不到里程数据，退出')
        return 2

    base_yaw = n.mc_yaw[-1]
    print('起始：LIO (%.2f, %.2f)，mc.yaw %.1f°'
          % (n.lio_start[0], n.lio_start[1], math.degrees(base_yaw)))
    print('指令：vx=%.2f vy=%.2f wz=%.2f，持续 %.1f s（预计移动 %.2f m）'
          % (args.vx, args.vy, args.wz, args.duration,
             math.hypot(args.vx, args.vy) * args.duration))

    n.mc_vx.clear(); n.mc_vy.clear(); n.mc_wz.clear()

    cmd = Twist()
    cmd.linear.x = args.vx
    cmd.linear.y = args.vy
    cmd.angular.z = args.wz
    t0 = time.time()
    while time.time() - t0 < args.duration:
        n.pub.publish(cmd)
        rclpy.spin_once(n, timeout_sec=0.02)
    # 停
    for _ in range(15):
        n.pub.publish(Twist())
        rclpy.spin_once(n, timeout_sec=0.02)
    time.sleep(1.0)
    for _ in range(20):
        rclpy.spin_once(n, timeout_sec=0.05)

    dx = n.lio_end[0] - n.lio_start[0]
    dy = n.lio_end[1] - n.lio_start[1]
    dist = math.hypot(dx, dy)
    dyaw = wrap(n.yaw_end - n.yaw_start)

    print()
    print('=== 结果 ===')
    print('  LIO 位移：Δx %+.3f  Δy %+.3f  → 移动 %.3f m，方向 %.1f°'
          % (dx, dy, dist, math.degrees(math.atan2(dy, dx))))
    print('  LIO 航向变化：%+.1f°' % math.degrees(dyaw))
    if n.mc_vx:
        print('  mc_odom 期间：vx 中位 %+.3f，vy 中位 %+.3f，wz 中位 %+.3f'
              % (statistics.median(n.mc_vx), statistics.median(n.mc_vy),
                 statistics.median(n.mc_wz)))
    print()
    # 把实际位移投到机身系（用 mc 起始 yaw）
    c, s = math.cos(base_yaw), math.sin(base_yaw)
    body_fwd = dx * c + dy * s
    body_lat = -dx * s + dy * c
    print('  实际位移在"mc 机身系"下：前向 %+.3f m，横向 %+.3f m' % (body_fwd, body_lat))
    if abs(args.vx) > 0.03:
        same = (body_fwd > 0) == (args.vx > 0)
        print('  指令 vx=%+.2f → 实际前向 %+.3f m  →  **%s**'
              % (args.vx, body_fwd, '同号（符号正确）' if same else '反号（需要取反）'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
