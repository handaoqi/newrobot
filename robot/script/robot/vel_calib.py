#!/usr/bin/env python3
"""速度轴标定：走一小段，同时记录 mc_odom 的 vx/vy 与 LIO 位移，反推轴与符号。

走 2 米、0.5 m/s，边收录。
"""
from __future__ import annotations

import argparse
import csv
import math
import time

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rclpy.node import Node


def yaw_of(q):
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


class Calib(Node):
    def __init__(self, out):
        super().__init__('vel_calib')
        self.pub = self.create_publisher(Twist, '/cmd_vel', 10)
        self.out = out
        self.rows = []
        self.t0 = time.time()
        self.create_subscription(Odometry, '/odom/mc_odom', self.on_mc, 50)
        self.create_subscription(Odometry, '/odom/lio_odom', self.on_lio, 20)
        self.mc = None
        self.lio = None
        self.mc_seen = False

    def on_mc(self, m):
        q = m.pose.pose.orientation
        self.mc = (m.twist.twist.linear.x, m.twist.twist.linear.y,
                   m.twist.twist.angular.z, yaw_of(q))
        self.mc_seen = True

    def on_lio(self, m):
        p = m.pose.pose.position
        self.lio = (p.x, p.y, yaw_of(m.pose.pose.orientation))

    def record(self, cmd_v, cmd_w):
        if not (self.mc and self.lio):
            return
        self.rows.append((time.time() - self.t0, cmd_v, cmd_w,
                          self.mc[0], self.mc[1], self.mc[2], self.mc[3],
                          self.lio[0], self.lio[1], self.lio[2]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--distance', type=float, default=2.0)
    ap.add_argument('--speed', type=float, default=0.5)
    ap.add_argument('--csv', default='/tmp/vel_calib.csv')
    args = ap.parse_args()

    rclpy.init()
    n = Calib(args.csv)
    t = time.time()
    while time.time() - t < 5 and not n.mc_seen:
        rclpy.spin_once(n, timeout_sec=0.1)
    if not n.mc_seen:
        print('收不到 mc_odom'); return 2

    # 静止 1.5 秒做基线
    t = time.time()
    while time.time() - t < 1.5:
        rclpy.spin_once(n, timeout_sec=0.02)
        n.pub.publish(Twist())
        n.record(0.0, 0.0)

    lio0 = n.lio
    print('开始走 %.1f 米（0.5 m/s）' % args.distance, flush=True)
    cmd = Twist(); cmd.linear.x = args.speed
    moved = 0.0
    last = time.time()
    t = time.time()
    while rclpy.ok() and time.time() - t < 30:
        rclpy.spin_once(n, timeout_sec=0.01)
        now = time.time(); dt = now - last; last = now
        n.pub.publish(cmd)
        n.record(args.speed, 0.0)
        if n.lio:
            moved = math.hypot(n.lio[0] - lio0[0], n.lio[1] - lio0[1])
        if moved >= args.distance:
            break

    for _ in range(25):
        n.pub.publish(Twist())
        rclpy.spin_once(n, timeout_sec=0.02)
        n.record(0.0, 0.0)
    time.sleep(0.5)
    for _ in range(15):
        rclpy.spin_once(n, timeout_sec=0.05)
        n.record(0.0, 0.0)

    with open(args.csv, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['t', 'cmd_v', 'cmd_w', 'mc_vx', 'mc_vy', 'mc_wz', 'mc_yaw',
                    'lio_x', 'lio_y', 'lio_yaw'])
        w.writerows(n.rows)

    # 分析
    if n.lio and lio0:
        dx = n.lio[0] - lio0[0]; dy = n.lio[1] - lio0[1]
        dist = math.hypot(dx, dy)
        print('LIO 位移 %.2f m（Δx %+.2f, Δy %+.2f）' % (dist, dx, dy))
        # 运动段（命令 > 0）的 mc 均值与 yaw
        seg = [r for r in n.rows if r[1] > 0.01]
        if seg:
            mvx = sum(r[3] for r in seg) / len(seg)
            mvy = sum(r[4] for r in seg) / len(seg)
            mwz = sum(r[5] for r in seg) / len(seg)
            yaw_mean = sum(r[6] for r in seg) / len(seg)
            spd = sum(math.hypot(r[3], r[4]) for r in seg) / len(seg)
            print('运动中 mc 均值：vx %+.3f  vy %+.3f  wz %+.3f  速度幅值 %.3f'
                  % (mvx, mvy, mwz, spd))
            print('运动方向（LIO）相对起始朝向：%.1f°'
                  % math.degrees(math.atan2(dy, dx)))
            # 单位向量比较
            if dist > 0.3 and spd > 0.05:
                ux, uy = dx / dist, dy / dist
                cvx, cvy = mvx / spd, mvy / spd
                print('  LIO 位移单位向量：(%+.2f, %+.2f)' % (ux, uy))
                print('  mc 速度单位向量：(%+.2f, %+.2f)' % (cvx, cvy))
                dot = ux * cvx + uy * cvy
                print('  两者夹角 %.1f°（0=同轴同向，180=完全反号）'
                      % math.degrees(math.acos(max(-1, min(1, dot)))))
    print('数据已存 %s（%d 行）' % (args.csv, len(n.rows)))
    rclpy.shutdown()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
