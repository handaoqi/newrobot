#!/usr/bin/env python3
"""原地转指定角度。正数 = 左转（逆时针），负数 = 右转。

按实测 yaw 增量判断，转到位就停，不靠时间。
"""
from __future__ import annotations

import argparse
import math
import time

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rclpy.node import Node


def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def yaw_of(q):
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


class Turn(Node):
    def __init__(self):
        super().__init__('turn_inplace')
        self.pub = self.create_publisher(Twist, '/cmd_vel', 10)
        self.create_subscription(Odometry, '/odom/mc_odom', self.on_mc, 50)
        self.create_subscription(Odometry, '/odom/lio_odom', self.on_lio, 20)
        self.yaw = 0.0
        self.raw = None
        self.mc_seen = False
        self.lio_yaw = None
        self.lio_start = None

    def on_mc(self, m):
        raw = yaw_of(m.pose.pose.orientation)
        if self.raw is None:
            self.yaw = 0.0
        else:
            self.yaw += wrap(raw - self.raw)
        self.raw = raw
        self.mc_seen = True

    def on_lio(self, m):
        y = yaw_of(m.pose.pose.orientation)
        if self.lio_start is None:
            self.lio_start = y
        self.lio_yaw = wrap(y - self.lio_start)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--angle', type=float, default=90.0, help='正=左转，负=右转')
    ap.add_argument('--wz', type=float, default=0.40, help='角速度 rad/s（给大一点）')
    ap.add_argument('--tolerance', type=float, default=3.0, help='容差 度')
    ap.add_argument('--lead', type=float, default=8.0,
                    help='提前量 度：提前这么多就停（补偿转动延迟，实测约 7-8°）')
    ap.add_argument('--timeout', type=float, default=15.0)
    args = ap.parse_args()

    rclpy.init()
    n = Turn()
    t0 = time.time()
    while time.time() - t0 < 5 and not n.mc_seen:
        rclpy.spin_once(n, timeout_sec=0.1)
    if not n.mc_seen:
        print('收不到 mc_odom，退出')
        return 2

    target = math.radians(args.angle)
    sign = 1.0 if args.angle >= 0 else -1.0
    print('原地转 %+.0f°（指令 wz=%+.2f rad/s）' % (args.angle, sign * args.wz), flush=True)

    cmd = Twist()
    cmd.angular.z = sign * args.wz
    stop_at = abs(target) - math.radians(args.lead)   # 提前量，补偿转动延迟
    t0 = time.time()
    while rclpy.ok():
        rclpy.spin_once(n, timeout_sec=0.01)
        turned = abs(n.yaw)
        if turned >= stop_at:
            break
        if time.time() - t0 > args.timeout:
            print('  超时', flush=True)
            break
        # 接近时降速，减小过冲
        cmd.angular.z = sign * args.wz * (0.4 if (stop_at - turned) < math.radians(15) else 1.0)
        n.pub.publish(cmd)

    for _ in range(30):
        n.pub.publish(Twist())
        rclpy.spin_once(n, timeout_sec=0.02)
    time.sleep(0.4)
    for _ in range(10):
        rclpy.spin_once(n, timeout_sec=0.05)

    print('完成：估算转了 %+.1f°，用时 %.1f s' % (math.degrees(n.yaw), time.time() - t0), flush=True)
    if n.lio_yaw is not None:
        print('     LIO 实测转了 %+.1f°' % math.degrees(n.lio_yaw), flush=True)
    rclpy.shutdown()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
